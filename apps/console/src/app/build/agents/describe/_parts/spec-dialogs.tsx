'use client';

/**
 * The two ways into a new agent beside the chat: a blank agent (a name and a role, the two a spec needs; most tabs then have "Draft part") and
 * a spec file, the one `opsai agents apply` takes and Versions exports. Both create with one POST of a spec under the
 * current team and land on the agent's Instructions. A file is read here and checked by the validate route, so Create
 * agent stays off until the server says the spec saves; nothing is stored before Create.
 */
import * as React from 'react';
import { useRouter } from 'next/navigation';
import { toast } from 'sonner';
import { CircleAlert, FileCode } from 'lucide-react';
import { parseDocument } from 'yaml';

import { DialogShell } from '@/components/shared/dialog-shell';
import { DropZone } from '@/components/shared/file-upload';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { useCreateFromSpec, validateSpec, type Spec, type SpecCheck } from '@/hooks/agent-draft-queries';
import { useTeam } from '@/hooks/use-team';
import { ApiError } from '@/lib/api/contract';

const MAX_BYTES = 1024 * 1024;
type Problem = { path: string; message: string };

/** The problems a refused create names, in the validate route's shape; any other failure is one line. */
function problemsOf(e: unknown): Problem[] {
  const listed = e instanceof ApiError ? ((e.details?.problems as Problem[] | undefined) ?? []) : [];
  return listed.length ? listed : [{ path: '', message: e instanceof Error ? e.message : 'The agent could not be created.' }];
}

function useCreateAndOpen(onProblems: (p: Problem[]) => void) {
  const router = useRouter();
  const create = useCreateFromSpec();
  const run = async (spec: Spec) => {
    try {
      const made = (await create.mutateAsync(spec)) as { id: string; name?: string };
      toast.success(`${made.name ?? 'The agent'} created as a draft.`);
      router.push(`/build/agents/${made.id}/instructions`);
    } catch (e) {
      onProblems(problemsOf(e));
    }
  };
  return { run, pending: create.isPending };
}

function Problems({ title, problems, testId }: { title: string; problems: Problem[]; testId: string }) {
  if (!problems.length) return null;
  return (
    <Alert variant="destructive" data-testid={testId}>
      <CircleAlert />
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription>
        <ul className="flex flex-col gap-1">
          {problems.map((p, i) => (
            <li key={i} className="min-w-0 break-words">
              {p.path && <code className="mr-1 font-mono text-xs">{p.path}</code>}
              {p.message}
            </li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}

export function BlankAgentDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const { team } = useTeam();
  const [name, setName] = React.useState('');
  const [role, setRole] = React.useState('');
  const [problems, setProblems] = React.useState<Problem[]>([]);
  const create = useCreateAndOpen(setProblems);
  const ready = !!name.trim() && !!role.trim();
  const submit = () => ready && create.run({ apiVersion: 'ops.ai/v2', name: name.trim(), role: role.trim() });
  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      title="Start a blank agent"
      description={`Created as a draft owned by ${team?.name ?? 'your team'}, with a name and a role only. Tools, Knowledge, Helpers and Evals then have “Draft part”.`}
      onSubmit={submit}
      footer={
        <div className="flex w-full flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <LoadingButton type="submit" isLoading={create.pending} loadingText="Creating…" disabled={!ready} data-testid="blank-create">
            Create agent
          </LoadingButton>
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        <FormField id="blank-name" label="Name">
          <Input id="blank-name" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} placeholder="Patient rebooking desk" autoFocus />
        </FormField>
        <FormField id="blank-role" label="Role" hint="One line on what it does. The model reads it first.">
          <Input id="blank-role" value={role} maxLength={400} onChange={(e) => setRole(e.target.value)} placeholder="Rebooks missed appointments and answers questions about the clinic’s hours." />
        </FormField>
        <Problems title="The agent could not be created" problems={problems} testId="blank-problems" />
      </div>
    </DialogShell>
  );
}

type Checked = { kind: 'none' } | { kind: 'checking'; file: string } | { kind: 'read'; file: string; spec: Spec; check: SpecCheck } | { kind: 'unreadable'; file: string; problems: Problem[] } | { kind: 'failed'; file: string; spec: Spec; message: string };

/** The file's text as a spec object, or the line it breaks on. YAML is a superset of JSON, so one parser reads both. */
function parseSpec(text: string): { spec: Spec } | { problem: Problem } {
  const doc = parseDocument(text, { prettyErrors: true });
  if (doc.errors.length) {
    const e = doc.errors[0];
    const line = e.linePos?.[0]?.line;
    return { problem: { path: line ? `line ${line}` : '', message: e.message.split('\n')[0] } };
  }
  const value: unknown = doc.toJS();
  if (!value || typeof value !== 'object' || Array.isArray(value)) return { problem: { path: '', message: 'The file is not an agent spec: it should hold one object with apiVersion ops.ai/v2.' } };
  return { spec: value as Spec };
}

export function UploadSpecDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const input = React.useRef<HTMLInputElement>(null);
  const [state, setState] = React.useState<Checked>({ kind: 'none' });
  const [refused, setRefused] = React.useState<Problem[]>([]);
  const create = useCreateAndOpen(setRefused);

  const check = async (file: string, spec: Spec) => {
    setState({ kind: 'checking', file });
    try {
      setState({ kind: 'read', file, spec, check: await validateSpec(spec) });
    } catch (e) {
      setState({ kind: 'failed', file, spec, message: e instanceof Error ? e.message : 'The check did not finish.' });
    }
  };
  const pick = async (files: File[]) => {
    const f = files[0];
    setRefused([]);
    if (!f) return;
    if (f.size > MAX_BYTES) return setState({ kind: 'unreadable', file: f.name, problems: [{ path: '', message: 'The file is over 1 MB. A spec is a few kilobytes; check it is the right file.' }] });
    const read = parseSpec(await f.text());
    if ('problem' in read) return setState({ kind: 'unreadable', file: f.name, problems: [read.problem] });
    await check(f.name, read.spec);
  };
  const ready = state.kind === 'read' && state.check.ok;
  const problems: Problem[] = state.kind === 'read' ? (state.check.problems as Problem[]) : state.kind === 'unreadable' ? state.problems : [];
  return (
    <DialogShell
      open={open}
      onOpenChange={(o) => {
        if (!o) setState({ kind: 'none' });
        onOpenChange(o);
      }}
      title="Upload a spec"
      description="The same file the command line applies. Export any agent from its Versions tab to get one. Nothing is saved until you press Create agent."
      footer={
        <div className="flex w-full flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <LoadingButton isLoading={create.pending} loadingText="Creating…" disabled={!ready} onClick={() => state.kind === 'read' && create.run(state.spec)} data-testid="upload-create">
            Create agent
          </LoadingButton>
        </div>
      }
    >
      <div className="flex flex-col gap-3" data-testid="upload-spec">
        <input
          ref={input}
          type="file"
          accept=".yaml,.yml,.json,application/json,application/yaml,text/yaml"
          className="sr-only"
          data-testid="upload-input"
          onChange={(e) => {
            void pick([...(e.target.files ?? [])]);
            e.target.value = '';
          }}
        />
        <DropZone title="Drop a spec file here, or choose one" rule="One .yaml or .json file, up to 1 MB" onChoose={() => input.current?.click()} onFiles={(f) => void pick(f)} scanning={state.kind === 'checking'} />
        {state.kind !== 'none' && (
          <div className="flex min-w-0 items-center gap-3 rounded-lg border px-3 py-2 text-sm" data-testid="upload-file">
            <FileCode className="size-4 shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1 truncate">{state.file}</span>
            <span role="status" className="shrink-0 text-xs text-muted-foreground">
              {state.kind === 'checking' ? 'Checking…' : ready ? 'Ready to create' : state.kind === 'failed' ? 'Not checked' : `${problems.length} ${problems.length === 1 ? 'problem' : 'problems'}`}
            </span>
          </div>
        )}
        <Problems title={state.kind === 'unreadable' ? 'The file could not be read' : `Fix ${problems.length === 1 ? 'this problem' : `${problems.length} problems`} to create this agent`} problems={problems} testId="upload-problems" />
        {state.kind === 'failed' && (
          <Alert data-testid="upload-check-failed">
            <CircleAlert />
            <AlertTitle>Could not check the spec</AlertTitle>
            <AlertDescription>
              <p>{state.message} Your file is still chosen.</p>
              <Button variant="outline" size="sm" className="mt-2" onClick={() => void check(state.file, state.spec)}>
                Try again
              </Button>
            </AlertDescription>
          </Alert>
        )}
        <Problems title="The agent could not be created" problems={refused} testId="upload-refused" />
      </div>
    </DialogShell>
  );
}
