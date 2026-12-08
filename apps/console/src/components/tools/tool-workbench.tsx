'use client';

import * as React from 'react';
import Link from 'next/link';
import { AlertTriangle, KeyRound, Wrench } from 'lucide-react';

import { PageLayout } from '@/components/page-layout';
import { AccessBadge } from '@/components/status-badges';
import { BuilderFieldset, BuilderOnly, ReadOnlyNotice } from '@/components/shared/builder-only';
import { SignInHeaderNotice } from '@/components/shared/sign-in-header-notice';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Row, Rows, Section } from '@/components/shared/surface';
import { HttpOperationBuilder, RequestView } from '@/components/tools/http-operation-builder';
import { MockAnswers } from '@/components/tools/mock-answers';
import { fieldDrafts, InputSchemaEditor, schemaOf, type FieldDraft } from '@/components/tools/input-schema-editor';
import { unusedInputs } from '@/components/tools/operation-sheet';
import { TestConsole } from '@/components/tools/test-console';
import { Input } from '@/components/ui/input';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Textarea } from '@/components/ui/textarea';
import { cn } from '@/lib/utils';
import type { ConnectionRef } from '@/lib/types/integrations';
import type { HttpOperationInput, ModuleOperation, OperationPatch, RunContextOption, ToolModule, ToolRunProps } from '@/lib/types/tool-modules';
import { SplitView } from '@/components/shared/setting/split-view';
import { appPageHref } from '@/lib/app-links';

export interface WorkbenchDraft {
  http: HttpOperationInput;
  input: FieldDraft[];
  transform: string;
}

const baseOf = (base: string) => base.replace(/\/+$/, '');
/**
 * The address every operation's path hangs off: the app's base address from its account, never the module's own.
 * Before an app is picked there is none, and the address field takes a path.
 */
export const baseOfApp = (connection: ConnectionRef | null | undefined): string => connection?.baseUrl ?? '';

export const draftOf = (op: ModuleOperation, base: string): WorkbenchDraft => ({
  http: { name: op.name, description: op.description, access: op.access, method: op.method ?? 'GET', url: `${baseOf(base)}${op.path ?? ''}`, headers: op.headers.map((h) => ({ ...h })), body: op.body ?? '', bodyEncoding: op.bodyEncoding },
  input: fieldDrafts(op.input),
  transform: op.responseTransform ?? '',
});

/**
 * Where a tool runs, as its page's address line: inside Ops AI for a built-in tool, nowhere yet while a plugin's account
 * waits for the sign-in that names its address, or nowhere for a tool with no app; else its method and address, which
 * breaks between path segments on a phone, never inside one.
 */
export function ToolAddress({ op, module, base }: { op: ModuleOperation; module: Pick<ToolModule, 'endpoint' | 'connection'>; base: string }) {
  const line = (text: string) => (
    <span className="text-xs text-muted-foreground" data-testid="op-call">
      {text}
    </span>
  );
  if (op.executor === 'local' || op.executor === 'code') return line('Runs inside Ops AI');
  if (module.endpoint === null) return line('Set when the app is signed in');
  if (!module.connection || !op.method) return line('No address yet');
  const parts = `${baseOf(base)}${op.path ?? ''}`.split('/');
  return (
    <span className="font-mono text-xs break-normal text-muted-foreground [overflow-wrap:normal]" data-testid="op-call">
      {`${op.method} `}
      {parts.map((p, i) => (
        <React.Fragment key={i}>
          {i > 0 && (
            <>
              /<wbr />
            </>
          )}
          {p}
        </React.Fragment>
      ))}
    </span>
  );
}

/** The tool's app, linked to its page, for the tool page's first line. */
export function ToolAppLink({ app }: { app: { id: string; name: string } | null | undefined }) {
  if (!app) return null;
  return (
    <Link href={appPageHref(app.id)} className="text-foreground underline-offset-4 hover:underline" data-testid="tool-app-link">
      {app.name}
    </Link>
  );
}

/** A URL off the app's address: another system is another app, so it cannot be saved. */
export function urlProblem(d: WorkbenchDraft, appBase: string): string | undefined {
  const base = baseOf(appBase);
  if (!base) return d.http.url && !d.http.url.startsWith('/') ? 'Start with a path, such as /accounts/{id}; the address comes from the app.' : undefined;
  return d.http.url !== base && !d.http.url.startsWith(`${base}/`) ? `Keep the app’s address, ${base}. Another address is another app.` : undefined;
}

/** What the draft changes against the operation, as a staged edit. */
export function patchOf(op: ModuleOperation, appBase: string, d: WorkbenchDraft): OperationPatch {
  const before = draftOf(op, appBase);
  const patch: OperationPatch = {};
  const base = baseOf(appBase);
  if (d.http.method !== before.http.method) patch.method = d.http.method;
  const path = d.http.url.slice(base.length) || '/';
  if (!urlProblem(d, appBase) && path !== (op.path ?? '')) patch.path = path;
  const headers = d.http.headers.filter((h) => h.key.trim()).map((h) => ({ key: h.key.trim(), value: h.value.trim() }));
  if (JSON.stringify(headers) !== JSON.stringify(op.headers)) patch.headers = headers;
  if ((d.http.body ?? '').trim() !== (op.body ?? '')) patch.body = (d.http.body ?? '').trim();
  if ((d.http.bodyEncoding ?? 'json') !== (op.bodyEncoding ?? 'json')) patch.bodyEncoding = d.http.bodyEncoding;
  if (JSON.stringify(schemaOf(d.input)) !== JSON.stringify(schemaOf(fieldDrafts(op.input)))) patch.input = schemaOf(d.input);
  if (d.transform.trim() !== (op.responseTransform ?? '')) patch.responseTransform = d.transform.trim() || null;
  return patch;
}

export interface ToolWorkbenchProps extends ToolRunProps {
  moduleId: string;
  /** The tool's title (a built-in or plugin tool's), else its name. */
  title: string;
  /** The tool's app, named and linked on the first line. */
  app?: { id: string; name: string } | null;
  /** Where the tool runs (ToolAddress), the header's second line. */
  address: React.ReactNode;
  /** A plugin's tool changes only with its plugin: its call shows as sent, with nothing to edit or stage. */
  readOnly?: boolean;
  /** What the module's own flag says the caller may do; false on a module the team only holds a workflow grant on. */
  canEdit?: boolean;
  /** The tool page's tabs (General, Logs), in the page header's tab slot. */
  tabs?: React.ReactNode;
  /** Shown below the tool's call: who uses the tool. */
  aside?: React.ReactNode;
  moduleName: string;
  /** The app's base address (baseOfApp): the request's address starts with it. */
  base: string;
  op: ModuleOperation;
  /** False when the module is not published: only the mock runs. */
  published: boolean;
  draft: WorkbenchDraft;
  onDraftChange: (d: WorkbenchDraft) => void;
  onStage: () => void;
  staging: boolean;
  /** What staging would change; the Stage button is off when it is empty. */
  dirty: boolean;
  /** Run contexts the panel offers: the module owner only. */
  contexts: RunContextOption[];
  /** More header actions, before Stage changes (the operation's access and approval policy). */
  extraActions?: React.ReactNode;
  /** The operation's call has a staged change: calls run the published call until the next publish. */
  stagedCall?: boolean;
  /** tools-service's refusal of the input schema, by field name, shown on that row. */
  inputErrors?: Record<string, string>;
}

/**
 * One operation on a full page: its definition on the left (request, inputs, secrets, mock, transform) and a run
 * on the right, with the request sent, the raw response, the transformed output and the gateway's log side by side. A run
 * uses the draft as it stands, so a transform is tried before it is staged (Mock answers from the saved mock answers); only staging and publishing change
 * what agents get.
 */
export function ToolWorkbench(p: ToolWorkbenchProps) {
  const { op, draft: d } = p;
  // With real connections on, an operation keeps an ordered list of mock answers in place of its one mock.
  const set = (patch: Partial<WorkbenchDraft>) => p.onDraftChange({ ...d, ...patch });
  const [secretValues, setSecretValues] = React.useState<Record<string, string>>({});
  // A value typed for one run leaves the page when the run ends, whether it answered or failed: React writes a controlled
  // input's value into its `value` attribute, so a kept state keeps the secret in the page's HTML.
  // Below lg the definition and the run are tabs; from lg both show side by side and the tabs are hidden.
  const [view, setView] = React.useState<'definition' | 'run'>('definition');
  const wasRunning = React.useRef(false);
  React.useEffect(() => {
    if (wasRunning.current && !p.running) setSecretValues({});
    wasRunning.current = p.running;
  }, [p.running]);
  const urlError = urlProblem(d, p.base);
  // A plugin's code fills what its call does not show (a page cursor), so an input its address never names is expected.
  const unused = p.readOnly ? [] : unusedInputs({ ...op, input: schemaOf(d.input).filter((f) => f.name) }, d.http);
  return (
    <PageLayout
      icon={Wrench}
      title={p.title}
      description={
        <span className="flex flex-col gap-0.5">
          <span>
            {op.description || `${p.moduleName} operation`}
            {p.app && (
              <>
                {' · '}
                <ToolAppLink app={p.app} />
              </>
            )}
          </span>
          {p.address}
          {p.stagedCall && <span className="text-xs text-warning-text">Staged; calls run the published call until you publish.</span>}
        </span>
      }
      backHref={`/data/tools/${p.moduleId}`}
      tabs={p.tabs}
      badge={<AccessBadge access={op.access} />}
      actions={
        <>
          {p.extraActions}
          {!p.readOnly && p.canEdit !== false && (
            <BuilderOnly area="tools">
              <LoadingButton isLoading={p.staging} loadingText="Staging…" onClick={p.onStage} disabled={!p.dirty || !!urlError} data-testid="workbench-stage">
                Stage changes
              </LoadingButton>
            </BuilderOnly>
          )}
        </>
      }
    >
      <ReadOnlyNotice noun="tools" area="tools" canEdit={p.canEdit} />
      <SignInHeaderNotice header={p.op.signInHeader} />
      <Tabs value={view} onValueChange={(v) => setView(v as 'definition' | 'run')} className="gap-4">
      <TabsList className="w-full lg:hidden" aria-label="Workbench">
        <TabsTrigger value="definition" id="wb-tab-definition" aria-controls="wb-panel-definition">
          Definition
        </TabsTrigger>
        <TabsTrigger value="run" id="wb-tab-run" aria-controls="wb-panel-run">
          Run
        </TabsTrigger>
      </TabsList>
      {/* The tabs sit outside the fieldset: a disabled fieldset disables every button in it, and a viewer must still reach Run. */}
      <BuilderFieldset area="tools" canEdit={p.canEdit}>
      <div data-testid="tool-workbench"><SplitView id="tool-workbench" defaultLeft={60} leftMin="35" rightMin="25" bare left={
<div id="wb-panel-definition" role="tabpanel" aria-labelledby="wb-tab-definition" className={cn('flex min-w-0 flex-col gap-4', view !== 'definition' && 'max-lg:hidden')}>
          <Section title="Request" description={p.readOnly ? 'What the gateway sends. The app’s plugin sets it; it changes when the plugin is updated.' : 'What the gateway sends. Path, query and headers may read {{SECRET}} and {{field}} values.'}>
            <div className="flex flex-col gap-4" data-testid="op-http">
              {p.readOnly ? <RequestView value={d.http} address={p.address} /> : <HttpOperationBuilder value={d.http} onChange={(http) => set({ http })} callOnly errors={{ url: urlError }} />}
              {unused.length > 0 && (
                <p className="flex items-start gap-1.5 text-xs text-warning-text" data-testid="op-unused-inputs">
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                  <span>
                    {unused.join(', ')} {unused.length === 1 ? 'is an input' : 'are inputs'} of this operation, but the URL, headers and body never use {unused.length === 1 ? 'it' : 'them'}. Agents may send {unused.length === 1 ? 'it' : 'them'} and the call drops {unused.length === 1 ? 'it' : 'them'}.
                  </span>
                </p>
              )}
            </div>
          </Section>
          <Section title="Inputs" description="What an agent may send.">
            <fieldset disabled={p.readOnly} className="contents">
              <InputSchemaEditor value={d.input} onChange={(input) => set({ input })} boundArg={op.binding?.arg} errors={p.inputErrors} />
            </fieldset>
          </Section>
          <Section title="Secrets" description="Read from the team's secrets. A value typed here is used for this run only and never stored." flush>
            {(op.secrets?.length ?? 0) === 0 ? (
              <p className="p-4 text-sm text-muted-foreground">This operation reads no secrets.</p>
            ) : (
              <Rows testId="workbench-secrets">
                {op.secrets!.map((s) => (
                  <Row
                    key={s.name}
                    leading={<KeyRound className="size-4 text-muted-foreground" />}
                    title={<span className="font-mono text-xs">{s.name}</span>}
                    description={
                      !s.set ? (
                        <Link href="/data/secrets?tab=secrets" className="text-warning-text underline-offset-4 hover:underline" data-testid={`secret-unset-${s.name}`}>
                          Not set in this module&apos;s team; set it in Settings
                        </Link>
                      ) : (
                        'Set in this team'
                      )
                    }
                    trailing={<Input type="password" aria-label={`${s.name} test value`} placeholder="Test value" value={secretValues[s.name] ?? ''} onChange={(e) => setSecretValues({ ...secretValues, [s.name]: e.target.value })} className="h-8 w-44 font-mono text-xs" autoComplete="off" />}
                  />
                ))}
              </Rows>
            )}
          </Section>
          <MockAnswers moduleId={p.moduleId} opId={op.id} />
          {!p.readOnly && (
            <Section title="Transform" description="A Jinja2 template over the response as data. The run applies it as typed.">
              <FormField id="wb-transform" label="Template" optional error={p.result?.transformError}>
                <Textarea id="wb-transform" rows={5} value={d.transform} onChange={(e) => set({ transform: e.target.value })} className="font-mono text-xs" placeholder={'{"balance": {{ data.balance }}}'} aria-invalid={!!p.result?.transformError} />
              </FormField>
            </Section>
          )}
        </div>
} right={
/* The module's test console, fixed to this operation: run as a workflow's case or the owner, against the mock or
            the test environment, with the draft above and any secret values typed here. */
<div id="wb-panel-run" role="tabpanel" aria-labelledby="wb-tab-run" className={cn('min-w-0 lg:sticky lg:top-4 lg:self-start', view !== 'run' && 'max-lg:hidden')} data-testid="module-test-panel">
          <TestConsole
            canEdit={p.canEdit}
            stacked
            fixedOperation
            operations={[p.op]}
            initialOperation={p.op.name}
            contexts={p.contexts}
            published={p.published}
            onRun={(input) => {
              const typed = Object.fromEntries(Object.entries(secretValues).filter(([, v]) => v !== ''));
              p.onRun({
                ...input,
                // A cleared Transform box is null: run with no transform, not the operation's saved one.
                // Mock answers from the operation's saved mock answers (test, else its example), never from a draft here.
                draft: { responseTransform: d.transform.trim() || null },
                secretValues: Object.keys(typed).length ? typed : undefined,
              });
            }}
            onReset={p.onReset}
            running={p.running}
            result={p.result}
            error={p.runError}
          />
        </div>
} /></div>
      </BuilderFieldset>
      </Tabs>
      {p.aside}
    </PageLayout>
  );
}

