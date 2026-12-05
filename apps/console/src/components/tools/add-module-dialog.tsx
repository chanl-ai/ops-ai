'use client';

import * as React from 'react';
import { AlertTriangle, Braces, Globe, Plug } from 'lucide-react';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FileUpload, uploadsBlocker, uploadsReady } from '@/components/shared/file-upload';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Stepper } from '@/components/shared/stepper';
import { SaveProblem } from '@/components/shared/save-problem';
import { HostHeldError } from '@/lib/api/held-host';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { plural } from '@/lib/format';
import type { ToolAccess } from '@/lib/types/domain';
import { useDiscoveredNames } from '@/hooks/tool-module-queries';
import type { DiscoveryResult, HttpOperationInput, ImportOperationsInput, ModuleInput, ModuleSource, OperationPick } from '@/lib/types/tool-modules';
import { cn } from '@/lib/utils';

import { ConnectionSelect } from './connection-select';
import { HttpOperationBuilder } from './http-operation-builder';
import { OperationPicker } from './operation-picker';
import { slugify } from '@/lib/validation/names';

const STEPS = ['Source', 'Operations'] as const;
type Kind = 'mcp' | 'openapi' | 'http';

const KINDS: { kind: Kind; label: string; hint: string; icon: typeof Plug; disabled?: string }[] = [
  { kind: 'mcp', label: 'MCP server', hint: 'Connect a remote server; choose which of its tools to expose', icon: Plug },
  { kind: 'openapi', label: 'OpenAPI spec', hint: 'Import a spec by URL or file; pick the operations', icon: Braces },
  { kind: 'http', label: 'HTTP operation', hint: 'Build one request: method, URL, headers, body', icon: Globe },
];

const EMPTY_HTTP: HttpOperationInput = { name: '', description: '', access: 'read', method: 'GET', url: '', headers: [{ key: 'Accept', value: 'application/json' }], body: '' };
/** Null for a valid https URL; otherwise what is wrong with it. */
function httpsProblem(raw: string) {
  let u: URL;
  try {
    u = new URL(raw.trim());
  } catch {
    return 'That is not a complete address. Enter it with https://, e.g. https://servicenow.harborpine.internal/mcp.';
  }
  if (u.protocol !== 'https:') return 'Use an https address; the gateway does not call plain http.';
  if (!u.hostname.includes('.')) return 'Enter the full host name, e.g. servicenow.harborpine.internal.';
  return null;
}

const kebab = (s: string) => slugify(s, { width: 200 });

/**
 * Import operations from an MCP server, an OpenAPI spec or one HTTP request. `create` saves a new draft module named
 * from what was read and opens its page; `append` adds the chosen operations to an existing module and offers MCP
 * and OpenAPI only. An HTTP or OpenAPI module may name the app it calls (group F): the app's connection gives the
 * address and sign-in, so an HTTP request is a path on it. Nothing here sends a module type or endpoint; the service
 * takes the kind from the source and the address from the app or the source.
 */
export function AddModuleDialog({
  open,
  onOpenChange,
  onDiscover,
  discovering,
  onCreate,
  creating,
  mode = 'create',
  moduleName,
  onAppend,
  moduleId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode?: 'create' | 'append';
  /** Append mode: shown in the title. */
  moduleName?: string;
  /** Append mode: the module the operations are for; the picker marks the ones it already has. */
  moduleId?: string;
  onAppend?: (input: ImportOperationsInput) => Promise<void>;
  /** Reads the source and keeps what it found for the picker, for `moduleId` in append mode. */
  onDiscover: (source: ModuleSource, moduleId?: string) => Promise<DiscoveryResult>;
  discovering: boolean;
  onCreate: (input: ModuleInput) => Promise<void>;
  creating: boolean;
}) {
  const [step, setStep] = React.useState(1);
  const [kind, setKind] = React.useState<Kind>('mcp');
  const [url, setUrl] = React.useState('');
  const [specUrl, setSpecUrl] = React.useState('');
  const [fileName, setFileName] = React.useState('');
  const [specFileId, setSpecFileId] = React.useState('');
  const [specWaiting, setSpecWaiting] = React.useState<string | undefined>();
  const [found, setFound] = React.useState<DiscoveryResult | null>(null);
  const [selected, setSelected] = React.useState<Map<string, ToolAccess>>(new Map());
  const [http, setHttp] = React.useState<HttpOperationInput>(EMPTY_HTTP);
  const [error, setError] = React.useState<unknown>(null);
  /** Errors that belong to one field render under it, not in the banner. */
  const [fieldErr, setFieldErr] = React.useState<Partial<Record<'url' | 'spec' | 'display' | 'name', string>>>({});
  const [touched, setTouched] = React.useState(false);
  const [connectionId, setConnectionId] = React.useState<{ id: string; name: string } | null>(null);
  const bodyRef = React.useRef<HTMLDivElement>(null);
  const names = useDiscoveredNames();

  React.useEffect(() => {
    if (!open) return;
    setStep(1);
    setKind('mcp');
    setUrl('');
    setSpecUrl('');
    setFileName('');
    setSpecFileId('');
    setSpecWaiting(undefined);
    setFound(null);
    setSelected(new Map());
    setHttp(EMPTY_HTTP);
    setError(null);
    setFieldErr({});
    setTouched(false);
    setConnectionId(null);
  }, [open]);


  const append = mode === 'append';
  // A path on the picked app's address, or a full https URL when no app is picked.
  const urlOk = (u: string) => (connectionId ? /^\/[^\s]*$/.test(u) : /^https:\/\/[^\s]+$/.test(u));
  const kinds = append ? KINDS.filter((k) => k.kind !== 'http') : KINDS;

  React.useEffect(() => {
    bodyRef.current?.scrollTo({ top: 0 });
  }, [step]);

  const httpErrors = touched ? { name: /^[a-z][a-z0-9_]{2,}$/.test(http.name) ? undefined : 'Use lower case letters, digits and underscores.', url: urlOk(http.url) ? undefined : connectionId ? 'Enter a path on the app, such as /accounts/{id}.' : 'Enter the full https URL.' } : undefined;

  async function next() {
    setError(null);
    setFieldErr({});
    if (step === 1) {
      if (kind === 'http') {
        setStep(2);
        return;
      }
      const source: ModuleSource | null =
        kind === 'mcp'
          ? url.trim()
            ? { kind: 'mcp', url: url.trim() }
            : null
          : specUrl.trim() || specFileId
            ? { kind: 'openapi', specUrl: specUrl.trim() || undefined, fileName: specFileId ? fileName : undefined, fileId: specFileId || undefined }
            : null;
      if (kind === 'openapi' && !specUrl.trim() && specWaiting) {
        setFieldErr({ spec: specWaiting });
        return;
      }
      if (!source) {
        setFieldErr(kind === 'mcp' ? { url: 'Enter the server’s address, e.g. https://servicenow.harborpine.internal/mcp.' } : { spec: 'Add the spec as a URL or a file.' });
        return;
      }
      if (source.kind === 'mcp') {
        const problem = httpsProblem(source.url);
        if (problem) return setFieldErr({ url: problem });
      }
      if (source.kind === 'openapi' && source.specUrl) {
        const problem = httpsProblem(source.specUrl);
        if (problem) return setFieldErr({ spec: problem });
      }
      try {
        const d = await onDiscover(source, append ? moduleId : undefined);
        // Reads start selected; writes are opt-in so nothing that changes data is exposed by default. The reads
        // come from the server, so a source with thousands of operations is never read whole into the browser.
        const reads = await names.mutateAsync({ discoveryId: d.id, access: ['read'] });
        setFound(d);
        setSelected(new Map(reads.map((o) => [o.name, o.access])));
        setStep(2);
      } catch (e) {
        // A host nobody listed waits on Security: the dialog says the request was sent, not that the address is wrong.
        if (e instanceof HostHeldError) return setError(e);
        // Discovery failures are about the address the user typed, so they sit on that field.
        const message = (e as Error).message;
        if (kind === 'mcp') setFieldErr({ url: message });
        else if (kind === 'openapi') setFieldErr({ spec: message });
        else setError(message);
      }
      return;
    }
  }

  const chosen: OperationPick[] = kind === 'http' ? [] : [...selected].map(([name, access]) => ({ name, access }));

  /** Saves straight from the operations step: the module is named from what was read, and renamed on its page. */
  async function finish() {
    setError(null);
    if (kind === 'http') {
      setTouched(true);
      if (!/^[a-z][a-z0-9_]{2,}$/.test(http.name) || !urlOk(http.url)) return;
    } else if (!chosen.length) {
      setError('Choose at least one operation.');
      return;
    }
    // The source the operations were read from: the service reads it again, so a picked operation's method and path
    // come from the document or server, never from this dialog.
    const source: ModuleSource = kind === 'mcp' ? { kind: 'mcp', url: url.trim() } : { kind: 'openapi', specUrl: specUrl.trim() || undefined, fileName: specFileId ? fileName : undefined, fileId: specFileId || undefined };
    try {
      if (append) {
        await onAppend?.({ source, operations: chosen });
        return;
      }
      const host = (() => {
        try {
          return new URL(http.url.replace(/\{[^}]+\}/g, 'x')).hostname.split('.')[0];
        } catch {
          return '';
        }
      })();
      // With an app picked, the module is named after it; the request is a path on the app's address.
      const app = connectionId?.name;
      const label = kind === 'http' ? (app ?? host.charAt(0).toUpperCase() + host.slice(1)) : (found?.system ?? '');
      await onCreate({
        name: kind === 'http' ? kebab(app ?? host) : (found?.suggestedName ?? kebab(label)),
        displayName: label,
        system: label,
        ...(connectionId && kind !== 'mcp' ? { connectionId: connectionId.id } : {}),
        operations: kind === 'http' ? undefined : chosen,
        source: kind === 'http' ? undefined : source,
        http: kind === 'http' ? http : undefined,
        uniqueName: true,
      });
    } catch (e) {
      setError(e);
    }
  }

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      size="lg"
      title={append ? `Import operations into ${moduleName ?? 'this module'}` : 'Import operations'}
      description={`Step ${step} of ${STEPS.length} · ${['Where the operations come from', kind === 'http' ? 'Build the operation' : 'Choose what workflows may call'][step - 1]}`}
      headerExtra={<Stepper steps={STEPS} current={step} className="pt-3" testId="module-stepper" />}
      bodyRef={bodyRef}
      panelClassName="h-[min(85vh,42rem)]"
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          <Button variant="outline" onClick={() => (step === 1 ? onOpenChange(false) : (setError(null), setStep(step - 1)))} disabled={creating || discovering}>
            {step === 1 ? 'Cancel' : 'Back'}
          </Button>
          {step < 2 ? (
            <LoadingButton isLoading={discovering || names.isPending} loadingText={kind === 'mcp' ? 'Reading the server…' : 'Reading the spec…'} onClick={next} data-testid="import-next">
              Next
            </LoadingButton>
          ) : (
            <LoadingButton isLoading={creating} loadingText="Saving…" onClick={finish} data-testid="import-save">
              {append ? `Import ${plural(chosen.length, 'operation')}` : 'Save draft'}
            </LoadingButton>
          )}
        </div>
      }
    >
      {!!error && (
        <div className="mb-3">
          <SaveProblem error={error} />
        </div>
      )}

      {step === 1 && (
        <div className="flex flex-col gap-5">
          <RadioGroup value={kind} onValueChange={(k) => setKind(k as Kind)} className="grid gap-2">
            {kinds.map((k) => (
              <label key={k.kind} htmlFor={`mk-${k.kind}`} className={cn('flex items-start gap-3 rounded-md border p-3', k.disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer', kind === k.kind && 'border-primary bg-primary/5')}>
                <RadioGroupItem value={k.kind} id={`mk-${k.kind}`} disabled={!!k.disabled} className="mt-0.5" />
                <k.icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0">
                  <span className="block text-sm font-medium">{k.label}</span>
                  <span className="block text-xs text-muted-foreground">{k.disabled ?? k.hint}</span>
                </span>
              </label>
            ))}
          </RadioGroup>
          {!append && kind !== 'mcp' && (
            <FormField id="import-app" label="App" optional hint="Its address and sign-in come from the app, so an HTTP request is a path on it. Add a custom app for one not listed.">
              <ConnectionSelect
                value={connectionId}
                onChange={(id, name) => setConnectionId({ id, name: name ?? '' })}
              />
            </FormField>
          )}
          {kind === 'mcp' && (
            <FormField id="mcp-url" label="Server URL" error={fieldErr.url} hint="Streamable HTTP endpoint. The gateway lists its tools now and keeps that list as the reviewed snapshot.">
              <Input id="mcp-url" value={url} aria-invalid={!!fieldErr.url} onChange={(e) => (setUrl(e.target.value), setFieldErr({}))} placeholder="e.g. https://servicenow.harborpine.internal/mcp" className="font-mono text-sm" />
            </FormField>
          )}
          {kind === 'openapi' && (
            <div className="flex flex-col gap-3">
              <FormField id="spec-url" label="Spec URL" optional error={fieldErr.spec}>
                <Input id="spec-url" value={specUrl} aria-invalid={!!fieldErr.spec} onChange={(e) => (setSpecUrl(e.target.value), setFieldErr({}))} placeholder="e.g. https://deposits.api.harborpine.internal/openapi.json" className="font-mono text-sm" />
              </FormField>
              <FormField id="spec-file" label="Or upload the spec" optional hint="OpenAPI 3.0 or 3.1.">
                <FileUpload
                  id="spec-file"
                  purpose="tool_spec"
                  onChange={(items) => {
                    const ready = uploadsReady(items) ? items[0] : undefined;
                    setSpecFileId(ready?.fileId ?? '');
                    setFileName(ready?.name ?? '');
                    setSpecWaiting(items.length ? uploadsBlocker(items) : undefined);
                    setFieldErr({});
                  }}
                />
              </FormField>
            </div>
          )}
        </div>
      )}

      {step === 2 && kind === 'http' && <HttpOperationBuilder value={http} onChange={setHttp} errors={httpErrors} />}
      {step === 2 && kind !== 'http' && found && (
        <div className="flex flex-col gap-3">
          <p className="text-sm text-muted-foreground">
            {found.system} lists {plural(found.operationTotal, 'operation')} at version {found.version}. Reads are selected; writes are opt-in.
          </p>
          {found.warnings.map((w) => (
            <Alert key={w}>
              <AlertTriangle className="size-4" />
              <AlertDescription>{w}</AlertDescription>
            </Alert>
          ))}
          <OperationPicker discoveryId={found.id} total={found.operationTotal} selected={selected} onChange={setSelected} />
        </div>
      )}

    </DialogShell>
  );
}
