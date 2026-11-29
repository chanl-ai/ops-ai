'use client';

import * as React from 'react';
import { ArrowLeftRight, CircleCheck, Pencil, Share2, Undo2 } from 'lucide-react';
import { toast } from 'sonner';

import { ConnectProviderDialog } from '@/components/models/connect-provider-dialog';
import { ConfirmActionDialog } from '@/components/shared/confirm-action-dialog';
import { FieldRow } from '@/components/shared/field-row';
import { QueryError } from '@/components/shared/query-states';
import { Section } from '@/components/shared/surface';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { useSharedDefault, useUseSharedModel } from '@/hooks/model-queries';
import type { SharedDefault } from '@/lib/types/models';

/** The provider types' names as the card shows them; any other type is shown by its id. */
const TYPE_LABELS: Record<string, string> = { 'azure-openai': 'Azure OpenAI', openai: 'OpenAI', 'openai-compatible': 'OpenAI-compatible', anthropic: 'Anthropic' };

const Name = ({ children }: { children: React.ReactNode }) => <code className="font-mono text-xs">{children}</code>;

/** The card's sentence: what serves the account's calls, naming only the aliases the shared model still answers. */
function summary(d: SharedDefault, holder: boolean) {
  if (holder) return 'Set for every workspace on this install. Workspaces use it read-only until they choose a default model of their own.';
  const own = d.aliases.filter((a) => a.ownServes);
  if (!own.length) return 'Chat and agents in this workspace use it, because the workspace has no default model of its own.';
  const still = d.aliases.filter((a) => !a.ownServes);
  return (
    <>
      Your workspace has its own {own.map((a, i) => <React.Fragment key={a.name}>{i > 0 && ', '}<Name>{a.name}</Name></React.Fragment>)}, so those calls use your model.
      {still.length > 0 && (
        <>
          {' '}
          {still.map((a, i) => <React.Fragment key={a.name}>{i > 0 && ', '}<Name>{a.name}</Name></React.Fragment>)} still {still.length > 1 ? 'use' : 'uses'} this one.
        </>
      )}
    </>
  );
}

/**
 * The install's shared default model above an account's own connections (models-service
 * `GET /v1/models/providers/shared`). An account admin sees whether it serves the workspace, and can go back to it
 * once the workspace has its own default; the holder of install.manage in the install's own account alone sees its
 * endpoint, region and key name and can change it. Renders nothing when the install offers no shared model.
 */
export function SharedModelCard() {
  const shared = useSharedDefault();
  const back = useUseSharedModel();
  const [confirming, setConfirming] = React.useState(false);
  const [changing, setChanging] = React.useState(false);

  if (shared.isPending)
    return (
      <Section title="Shared default model">
        <div className="flex flex-col gap-3 p-4">
          <Skeleton className="h-4 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
          <Skeleton className="h-4 w-1/3" />
        </div>
      </Section>
    );
  if (shared.isError) {
    // 404: public sign-up is on, or none is stored; the page is then as it was before shared models.
    if ((shared.error as { status?: number }).status === 404) return null;
    return <QueryError what="the shared default model" onRetry={() => shared.refetch()} retrying={shared.isFetching} error={shared.error} testId="shared-model-error" />;
  }
  const d = shared.data;
  const holder = d.baseUrl !== undefined && d.baseUrl !== null;
  const own = d.aliases.filter((a) => a.ownServes).map((a) => a.name);
  return (
    <>
      <Section
        title={
          <span className="flex items-center gap-2">
            <Share2 className="size-4 text-muted-foreground" aria-hidden /> Shared default model
          </span>
        }
        description={summary(d, holder)}
        actions={
          holder ? (
            <Button size="sm" variant="outline" onClick={() => setChanging(true)}>
              <Pencil className="size-4" /> Change
            </Button>
          ) : own.length > 0 ? (
            <Button size="sm" variant="outline" title="Use the shared model" onClick={() => setConfirming(true)}>
              <Undo2 className="size-4" /> Use shared
            </Button>
          ) : null
        }
      >
        <div className="flex flex-col px-4 py-2" data-testid="shared-model">
          <FieldRow label="Provider" value={TYPE_LABELS[d.type] ?? d.type} />
          <FieldRow label="Model" value={d.modelId} />
          <FieldRow label="Serves" value={d.aliases.map((a) => a.name).join(', ')} mono />
          <FieldRow
            label="Status"
            value={
              own.length ? (
                <Badge variant="outline">
                  <ArrowLeftRight className="size-3" aria-hidden /> Replaced by your own default
                </Badge>
              ) : (
                <Badge variant="secondary">
                  <CircleCheck className="size-3" aria-hidden /> In use
                </Badge>
              )
            }
          />
          {holder ? (
            <>
              <FieldRow label="Endpoint" value={d.baseUrl} mono wrap />
              {d.apiVersion && <FieldRow label="API version" value={d.apiVersion} mono />}
              <FieldRow label="Region" value={d.region ?? 'Not applicable'} />
              <FieldRow label="Signs in with" value={d.keyRef ?? 'No key'} mono={!!d.keyRef} />
            </>
          ) : (
            <FieldRow label="Key" value="Held by the install. Nobody in this workspace can read it." wrap />
          )}
          {d.aliases.some((a) => !a.priced) && <FieldRow label="Price" value="Not priced: a call under a spend cap is refused." wrap />}
        </div>
      </Section>
      <ConfirmActionDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Use the shared model?"
        consequence={`This deletes your workspace's own ${own.join(' and ')}. Agents and chat that ask for ${own.length > 1 ? 'them' : 'it'} use the install's shared model from the next call.`}
        note="Your connection and key stay, so you can choose your own default again later."
        runsNow
        destructive
        confirmLabel="Use the shared model"
        isPending={back.isPending}
        onConfirm={async () => {
          try {
            await back.mutateAsync(own);
            toast.success('Using the shared model', { description: `${own.join(' and ')} now ${own.length > 1 ? 'call' : 'calls'} the install's model.` });
            setConfirming(false);
          } catch (e) {
            toast.error('Couldn’t go back to the shared model', { description: (e as Error).message });
          }
        }}
      />
      {holder && <ConnectProviderDialog open={changing} onOpenChange={setChanging} scope="install" onConnected={(row) => toast.success(`Connected ${row.name}`, { description: 'Point the shared aliases at it to use it.' })} />}
    </>
  );
}
