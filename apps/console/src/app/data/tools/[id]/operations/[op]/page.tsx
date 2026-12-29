'use client';

import * as React from 'react';
import { useParams } from 'next/navigation';
import { SearchX, ShieldCheck, Wrench } from 'lucide-react';
import { toast } from 'sonner';

import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { QueryError } from '@/components/shared/query-states';
import { RecordSkeleton } from '@/components/shared/record-skeleton';
import { OperationSheet } from '@/components/tools/operation-sheet';
import { ToolTabs } from '@/components/tools/tool-tabs';
import { UsedBySection } from '@/components/tools/used-by';
import { appliedNowSentence, looserSentence } from '@/components/tools/staged-text';
import { RestTool } from '@/components/tools/rest-tool';
import { baseOfApp, draftOf, patchOf, ToolAddress, ToolWorkbench, type WorkbenchDraft } from '@/components/tools/tool-workbench';
import { Button } from '@/components/ui/button';
import { useCan, useCanBuild } from '@/hooks/me-queries';
import { useToolRow } from '@/hooks/queries';
import { useSetModuleConnection, useTestModule, useToolModule, useUpdateOperation } from '@/hooks/tool-module-queries';
import { ApiError } from '@/lib/api/contract';
import type { ModuleTestInput, OperationPatch } from '@/lib/types/tool-modules';

/** One tool operation on its own page: edit its call, inputs, mock and transform, and try them before staging. A
 * REST operation is laid out as an API client lays out a request. */
export default function OperationWorkbenchPage() {
  const params = useParams<{ id: string; op: string }>();
  const name = decodeURIComponent(params.op);
  const mod = useToolModule(params.id);
  // Who uses this tool, joined by the API: the agents granted it and the workflows that call it.
  const usedBy = useToolRow(name);
  const test = useTestModule();
  const update = useUpdateOperation();
  const teamEdits = useCanBuild('tools');
  const mayAnswer = useCan('approvals', 'manage') === true;
  const [policyOpen, setPolicyOpen] = React.useState(false);
  const [inputErrors, setInputErrors] = React.useState<Record<string, string>>({});
  const [saveProblems, setSaveProblems] = React.useState<string[]>([]);
  const setConnection = useSetModuleConnection();
  const m = mod.data;
  const op = m?.operations.find((o) => o.name === name);
  const [draft, setDraft] = React.useState<WorkbenchDraft | null>(null);
  // A fresh definition after staging (or another tab's edit) replaces the draft; typing in between is kept.
  // The address comes from the app's connection, never the module: its base address per environment.
  const base = baseOfApp(m?.connection);
  const loaded = op && m ? JSON.stringify(draftOf(op, base)) : '';
  React.useEffect(() => {
    if (op && m) setDraft(draftOf(op, base));
  }, [loaded]); // eslint-disable-line react-hooks/exhaustive-deps

  if (mod.isPending) return <RecordSkeleton />;
  if (mod.isError)
    return (
      <PageLayout icon={Wrench} title="Tool operation" backHref="/data/tools">
        <QueryError what="these tools" onRetry={() => mod.refetch()} retrying={mod.isFetching} error={mod.error} />
      </PageLayout>
    );
  if (!m || !op || !draft)
    return (
      <PageLayout icon={Wrench} title={name} backHref={`/data/tools/${params.id}`}>
        <EmptyState icon={SearchX} title="No such operation" description={`${m?.displayName ?? 'These tools'} has no operation named ${name}.`} />
      </PageLayout>
    );

  const patch = patchOf(op, base, draft);
  // The tool's title and app, from its row in the tools list (GET /v1/tools/{id}), the same words the list shows.
  const heading = { title: usedBy.data?.title ?? op.name, app: usedBy.data?.app ?? null, address: <ToolAddress op={op} module={m} base={base} /> };
  const stagedCall = m.pendingChanges.some((c) => c.operation === op.name && c.kind === 'schema_changed');
  // A save that only makes the tool ask more applies at once; anything else is staged for Security. The service
  // decides which, so the toast reads it from this tool's staged changes before and after the save.
  const stagedFor = (changes: typeof m.pendingChanges) => JSON.stringify(changes.filter((c) => c.operation === op.name));
  const stagedBefore = stagedFor(m.pendingChanges);
  const stage = (p: OperationPatch) =>
    update.mutateAsync({ id: m.id, operationId: op.id, patch: p }).then(
      (saved) => {
        setInputErrors({});
        setSaveProblems([]);
        const after = saved.operations.find((o) => o.id === op.id);
        // Only the lines this save staged: an earlier staged change on the same tool does not make this one staged.
        const was = new Set(m.pendingChanges.filter((c) => c.operation === op.name).map((c) => `${c.kind}:${c.detail}`));
        const staged = saved.pendingChanges.filter((c) => c.operation === op.name && !was.has(`${c.kind}:${c.detail}`));
        const newlyStaged = stagedFor(saved.pendingChanges) !== stagedBefore;
        // What calls run moved only where the save applied at once; the service reports it (liveAnswer, liveApprovers).
        const tighter = appliedNowSentence(op, after);
        // Which of the staged lines Security reviews is the service's call (`major`), not a reading of the wording.
        const sent = staged.filter((c) => c.major);
        // A save during a review keeps its stricter approval and refuses the rest; the service names what it refused.
        if (saved.notSaved)
          toast.warning(`Saved part of ${op.name}`, {
            description: (
              <>
                {tighter && <span className="block">Applies now: {tighter}.</span>}
                <span className="block">{saved.notSaved.message}</span>
              </>
            ),
          });
        else if (!newlyStaged)
          toast.success(`Saved ${op.name}`, tighter ? { description: 'Applies now. Agents ask before it runs on their next call.' } : undefined);
        else if (tighter && staged.length > 0)
          toast.success(`Saved ${op.name}`, {
            description: (
              <>
                <span className="block">Applies now: {tighter}.</span>
                <span className="block">Sent to Security: {(sent.length ? sent : staged).map(looserSentence).join('; ')}.</span>
              </>
            ),
          });
        else toast.success(`Staged changes to ${op.name}`, { description: 'Security reviews this before it applies. To send it, publish from the Versions tab.' });
      },
      (e: Error) => {
        // A refused input schema names its field (input.<name>); the reason shows on that row. A refused call lists every
        // problem at once (details.problems), shown together above the request.
        const field = e instanceof ApiError ? String(e.details?.field ?? '') : '';
        const problems = e instanceof ApiError && Array.isArray(e.details?.problems) ? (e.details.problems as string[]) : [];
        if (field.startsWith('input.')) setInputErrors({ [field.slice(6)]: e.message });
        else if (problems.length && op.executor === 'http') setSaveProblems(problems);
        else toast.error('Couldn’t save the change', { description: e.message });
        throw e;
      },
    );

  // The sheet holds the tool's settings and, for a write, the team's own answer, which approvals.manage alone changes.
  const policy = ((m.canEdit ?? teamEdits) || (mayAnswer && op.access === 'write')) && (
    <Button variant="outline" onClick={() => setPolicyOpen(true)} data-testid="workbench-policy">
      <ShieldCheck className="size-4" /> Access and approval
    </Button>
  );
  const run = {
    onRun: (input: ModuleTestInput) => test.mutate({ id: m.id, ...input }),
    onReset: () => test.reset(),
    running: test.isPending,
    result: test.data,
    runError: test.error?.message,
  };

  return (
    <>
      {op.executor === 'http' ? (
        <RestTool
          tabs={<ToolTabs moduleId={m.id} operation={op.name} />}
          aside={<UsedBySection row={usedBy} />}
          moduleId={m.id}
          moduleName={m.displayName}
          {...heading}
          base={base}
          op={op}
          published={m.status === 'published'}
          draft={draft}
          onDraftChange={setDraft}
          onSave={() => void stage(patch).catch(() => undefined)}
          saving={update.isPending}
          dirty={Object.keys(patch).length > 0}
          saveProblems={saveProblems}
          connection={m.connection}
          settingConnection={setConnection.isPending}
          onConnectionChange={(connectionId) =>
            setConnection.mutate(
              { id: m.id, connectionId },
              { onSuccess: (x) => toast.success(`Calls ${x.connection?.name} now`), onError: (e) => toast.error('Couldn’t change the app', { description: e.message }) },
            )
          }
          stagedCall={stagedCall}
          inputErrors={inputErrors}
          canEdit={m.canEdit}
          extraActions={policy}
          {...run}
        />
      ) : (
      <ToolWorkbench
        tabs={<ToolTabs moduleId={m.id} operation={op.name} />}
        aside={<UsedBySection row={usedBy} />}
        moduleId={m.id}
        moduleName={m.displayName}
        {...heading}
        readOnly={Boolean(m.templateId?.startsWith('plugin:'))}
        base={base}
        op={op}
        published={m.status === 'published'}
        draft={draft}
        onDraftChange={setDraft}
        onStage={() => void stage(patch).catch(() => undefined)}
        staging={update.isPending}
        dirty={Object.keys(patch).length > 0}
        contexts={m.runContexts}
        {...run}
        stagedCall={stagedCall}
        inputErrors={inputErrors}
        canEdit={m.canEdit}
        extraActions={policy}
      />
      )}
      <OperationSheet policyOnly canEdit={m.canEdit} op={policyOpen ? op : null} base={base} stagedCall={stagedCall} staged={m.pendingChanges.filter((c) => c.operation === op.name)} reviewOpen={m.versions.some((v) => v.status === 'in_review')} onOpenChange={setPolicyOpen} saving={update.isPending} onSave={(p) => stage(p)} />
    </>
  );
}
