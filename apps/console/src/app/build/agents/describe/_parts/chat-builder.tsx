'use client';

import * as React from 'react';
import { useRouter } from 'next/navigation';
import { Check, CircleAlert, Clock, FileQuestion, Play, RotateCcw, Sparkles } from 'lucide-react';
import { toast } from 'sonner';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { PageLayout } from '@/components/page-layout';
import { ChatBubble, ChatPrompt, ChatResponse, ChatThinking, ChatToolCall, type ChatToolState } from '@/components/shared/chat-blocks';
import { Suggestion, Suggestions } from '@/components/ai-elements/suggestion';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { EmptyState } from '@/components/shared/empty-state';
import { FormField } from '@/components/shared/form-field';
import { JsonInput } from '@/components/shared/json-input';
import { LeaveGuard } from '@/components/shared/leave-guard';
import { Row, Rows, Section } from '@/components/shared/surface';
import { TemplatesGallery } from '@/components/templates/templates-gallery';
import { BlankAgentDialog, UploadSpecDialog } from './spec-dialogs';
import { draftSpec, trySpec, useCreateFromSpec, type DraftSection, type PartName, type Spec, type SpecDraft, type SpecTry } from '@/hooks/agent-draft-queries';
import { ApiError } from '@/lib/api/contract';

const SUGGESTIONS = [
  'Answer meter-read disputes from the customer’s reads and bills. Never change a bill.',
  'Rebook missed clinic visits from the calendar, and ask before moving anyone.',
  'Triage new bug reports and hand severe ones to the on-call agent.',
];
/** Parts the chat names as text; any other part is changed as its JSON fields. */
const TEXT_PARTS = new Set<PartName>(['instructions']);
const NOTHING = 'Nothing proposed.';

type Decision = 'accepted' | 'skipped';
type Said = { from: 'user' | 'assistant'; text: string };
type Phase = { kind: 'idle' } | { kind: 'drafting'; since: number } | { kind: 'stopped' } | { kind: 'unavailable' } | { kind: 'limit'; at: string } | { kind: 'failed'; message: string };

/** "15:00" in the reader's time, from the 429's retryAt. */
const clock = (iso: unknown) => (typeof iso === 'string' ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'the top of the hour');
const mmss = (ms: number) => `${Math.floor(ms / 60_000)}:${String(Math.floor((ms % 60_000) / 1000)).padStart(2, '0')}`;

export function ChatBuilder() {
  const router = useRouter();
  const create = useCreateFromSpec();
  const [description, setDescription] = React.useState('');
  const [input, setInput] = React.useState('');
  const [said, setSaid] = React.useState<Said[]>([]);
  const [draft, setDraft] = React.useState<SpecDraft | null>(null);
  const [spec, setSpec] = React.useState<Spec>({});
  const [decided, setDecided] = React.useState<Partial<Record<PartName, Decision>>>({});
  const [phase, setPhase] = React.useState<Phase>({ kind: 'idle' });
  const [now, setNow] = React.useState(0);
  const [changing, setChanging] = React.useState<DraftSection | null>(null);
  const [trying, setTrying] = React.useState(false);
  const [created, setCreated] = React.useState(false);
  const [createProblems, setCreateProblems] = React.useState<string[]>([]);
  const stop = React.useRef<AbortController | null>(null);
  const [opened, setOpened] = React.useState<'blank' | 'upload' | null>(null);

  const drafting = phase.kind === 'drafting';
  React.useEffect(() => {
    if (!drafting) return;
    setNow(Date.now());
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [drafting]);
  React.useEffect(() => {
    return () => stop.current?.abort();
  }, []);

  const named = (d: Decision) => (Object.keys(decided) as PartName[]).filter((k) => decided[k] === d);

  /** `again` re-sends the last message after Stop or an error, without a second bubble. */
  async function send(text: string, first: boolean, again = false) {
    const ctl = new AbortController();
    stop.current = ctl;
    const desc = first ? text : description;
    if (first) setDescription(text);
    if (!again) setSaid((s) => [...s, { from: 'user', text }]);
    setInput('');
    setPhase({ kind: 'drafting', since: Date.now() });
    try {
      const got = await draftSpec({ description: desc, message: first ? undefined : text, draft: draft ? spec : undefined, accepted: named('accepted'), skipped: named('skipped') }, ctl.signal);
      setDraft(got);
      setSpec(got.spec as Spec);
      setSaid((s) => [...s, { from: 'assistant', text: got.reply }]);
      setPhase({ kind: 'idle' });
    } catch (e) {
      if (ctl.signal.aborted) setPhase({ kind: 'stopped' });
      else if (e instanceof ApiError && e.status === 503) setPhase({ kind: 'unavailable' });
      else if (e instanceof ApiError && e.status === 429) setPhase({ kind: 'limit', at: clock(e.details?.retryAt) });
      else if (e instanceof DOMException && e.name === 'TimeoutError') setPhase({ kind: 'failed', message: 'Drafting took longer than three minutes, so it was stopped. Nothing was saved. Send the description again, or start a blank agent.' });
      else setPhase({ kind: 'failed', message: e instanceof Error ? e.message : 'Drafting failed.' });
    } finally {
      if (stop.current === ctl) stop.current = null;
    }
  }

  // Only parts with something to decide are listed: thirteen rows, most reading "Nothing proposed", would bury the
  // five that matter. A part with nothing drafted is left to the agent's tabs after Create.
  const parts = (draft?.sections ?? []).filter((s) => summary(s, spec) !== NOTHING || s.problems.length > 0 || decided[s.name]);
  const accepted = named('accepted').length;
  const blocking = parts.filter((p) => p.problems.length > 0 && decided[p.name] !== 'skipped' && decided[p.name] !== 'accepted');
  // Skipped parts are left out of what is tried and created.
  const finalSpec = React.useMemo(() => {
    const out: Spec = { ...spec };
    for (const p of parts) if (decided[p.name] === 'skipped') for (const k of Object.keys(p.patch)) delete out[k];
    return out;
  }, [spec, parts, decided]);
  const name = typeof spec.name === 'string' && spec.name ? spec.name : 'New agent';
  // Create waits until every listed part is accepted, changed or skipped, so nothing is saved that was not looked at.
  const undecided = parts.length - named('accepted').length - named('skipped').length;
  const canCreate = !!draft && !drafting && blocking.length === 0 && undecided <= 0 && !create.isPending;

  async function createAgent() {
    setCreateProblems([]);
    try {
      const made = (await create.mutateAsync(finalSpec)) as { id: string; name?: string };
      setCreated(true);
      toast.success(`${made.name ?? name} created as a draft.`);
      router.push(`/build/agents/${made.id}/instructions`);
    } catch (e) {
      const problems = e instanceof ApiError ? ((e.details?.problems as { path?: string; message?: string }[] | undefined) ?? []) : [];
      setCreateProblems(problems.length ? problems.map((p) => `${p.path ?? ''} ${p.message ?? ''}`.trim()) : [e instanceof Error ? e.message : 'The agent could not be created.']);
    }
  }

  const decide = (p: PartName, d: Decision | undefined) => setDecided((m) => ({ ...m, [p]: d }));
  const status = (s: DraftSection) => {
    if (s.problems.length) return <p className="mt-1 text-xs text-warning-text">Needs a change: {s.problems.map((p) => p.message).join(' ')}</p>;
    if (s.status === 'empty') return <p className="mt-1 text-xs text-muted-foreground">Empty.{s.why ? ` ${s.why}` : ''}</p>;
    return s.why ? <p className="mt-1 text-xs text-muted-foreground">{s.why}</p> : null;
  };

  const createButton = (
    <Button onClick={createAgent} disabled={!canCreate} data-testid="builder-create">
      {create.isPending ? 'Creating…' : 'Create agent'}
    </Button>
  );

  const dialogs = (
    <>
      <BlankAgentDialog open={opened === 'blank'} onOpenChange={(o) => setOpened(o ? 'blank' : null)} />
      <UploadSpecDialog open={opened === 'upload'} onOpenChange={(o) => setOpened(o ? 'upload' : null)} />
    </>
  );

  if (!description)
    return (
      <PageLayout icon={Sparkles} title="New agent" description="Describe the job and accept each part the chat drafts. Nothing is saved until you press Create agent.">
        {dialogs}
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 pt-4" data-testid="builder-start">
          <div>
            <h2 className="text-base font-medium">What should this agent do?</h2>
            <p className="text-sm text-muted-foreground">Say it the way you would brief a new colleague: the job, who it serves, and what it must never do.</p>
          </div>
          <ChatPrompt value={input} onChange={setInput} onSubmit={() => send(input.trim(), true)} canSubmit={input.trim().length > 0} streaming={false} onStop={() => undefined} placeholder="An agent that…" autoFocus />
          <div className="min-w-0">
            <Suggestions>
              {SUGGESTIONS.map((s) => (
                <Suggestion key={s} suggestion={s} onClick={setInput} />
              ))}
            </Suggestions>
          </div>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
            <span>Or</span>
            <Button variant="outline" size="sm" onClick={() => setOpened('blank')} data-testid="builder-blank">
              Start blank
            </Button>
            <Button variant="outline" size="sm" onClick={() => setOpened('upload')} data-testid="builder-upload">
              Upload spec
            </Button>
            <TemplatesGallery kind="agent" href="/build/agents" />
          </div>
        </div>
      </PageLayout>
    );

  const latest = said.length ? said.length - 1 : -1;
  return (
    <PageLayout
      icon={Sparkles}
      title="New agent"
      description={draft ? name : 'Nothing is saved until you press Create agent.'}
      badge={<Badge variant="outline">Not saved</Badge>}
      actions={createButton}
    >
      <LeaveGuard unsaved={!created} />
      {dialogs}
      <div className="grid gap-4 pt-4 lg:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-4" data-testid="builder-chat">
          {said.map((m, i) => (
            <ChatBubble key={i} from={m.from}>
              {m.from === 'assistant' ? <ChatResponse text={m.text} renderCitation={() => null} /> : m.text}
            </ChatBubble>
          ))}
          {drafting && <ChatThinking label={`Drafting instructions, tools, knowledge and eval cases · ${mmss(Math.max(0, now - phase.since))}, a draft takes about a minute`} />}
          {phase.kind === 'stopped' && (
            <div className="flex flex-col items-start gap-2" data-testid="builder-stopped">
              <p className="text-xs text-muted-foreground">Drafting stopped. Nothing was drafted or saved. The draft you stopped still counts toward this hour’s limit.</p>
              <Button variant="ghost" size="sm" onClick={() => send(said[latest]?.text ?? description, !draft, true)}>
                <RotateCcw /> Send again
              </Button>
            </div>
          )}
          {phase.kind === 'unavailable' && (
            <div className="flex flex-col gap-3" data-testid="builder-unavailable">
              <Alert>
                <CircleAlert />
                <AlertTitle>Could not draft: the drafting model is not answering</AlertTitle>
                <AlertDescription>Nothing was saved. Start a blank agent and fill in the tabs yourself, or send the description again in a few minutes.</AlertDescription>
              </Alert>
              <div className="flex flex-wrap gap-2">
                <Button variant="outline" onClick={() => setOpened('blank')} data-testid="builder-unavailable-blank">
                  Start blank
                </Button>
                <Button variant="ghost" onClick={() => send(said[latest]?.text ?? description, !draft, true)}>
                  <RotateCcw /> Send again
                </Button>
              </div>
            </div>
          )}
          {phase.kind === 'limit' && (
            <Alert data-testid="builder-limit">
              <Clock />
              <AlertTitle>You have used this hour’s drafts</AlertTitle>
              <AlertDescription>
                Drafting is available again at {phase.at}.{draft ? ` The ${accepted} parts you accepted are kept, and you can still try the agent and create it.` : ''}
              </AlertDescription>
            </Alert>
          )}
          {phase.kind === 'failed' && (
            <Alert variant="destructive" data-testid="builder-failed">
              <CircleAlert />
              <AlertTitle>Could not draft</AlertTitle>
              <AlertDescription>{phase.message}</AlertDescription>
            </Alert>
          )}
          {draft?.usage.partial && !drafting && (
            <Alert data-testid="builder-partial">
              <CircleAlert />
              <AlertTitle>This draft is not complete</AlertTitle>
              <AlertDescription>Drafting reached its limit before every part was filled. Ask for the missing parts in a message, or fill them on the agent’s tabs after you create it.</AlertDescription>
            </Alert>
          )}
          <ChatPrompt
            value={input}
            onChange={setInput}
            onSubmit={() => send(input.trim(), !draft)}
            canSubmit={input.trim().length > 0 && phase.kind !== 'limit'}
            streaming={drafting}
            onStop={() => stop.current?.abort()}
            placeholder={phase.kind === 'limit' ? `Drafting is paused until ${phase.at}` : draft ? 'Ask for a change, for example “also explain estimated reads”…' : 'Describe the agent…'}
          />
        </div>
        <div className="min-w-0">
          <Section
            title="Draft"
            description={drafting ? 'Drafting the parts…' : draft ? `${accepted} of ${parts.length} parts accepted · not saved yet${undecided > 0 ? ' · accept, change or skip each part to create the agent' : ''}` : 'Nothing drafted'}
            actions={
              draft && !drafting ? (
                <Button variant="outline" size="sm" onClick={() => setTrying(true)} data-testid="builder-try">
                  <Play /> Try it
                </Button>
              ) : undefined
            }
            flush
          >
            {drafting ? (
              <div className="flex flex-col gap-3 p-4" data-testid="builder-drafting">
                <Skeleton className="h-10 w-full" />
                <Skeleton className="h-10 w-full" />
                <Skeleton className="h-10 w-4/5" />
              </div>
            ) : !draft ? (
              <EmptyState icon={FileQuestion} title="No draft yet" description="The parts appear here once a draft comes back." />
            ) : (
              <Rows testId="builder-parts">
                {parts.map((p) => (
                  <Row
                    key={p.name}
                    wrap
                    title={p.title}
                    description={summary(p, spec)}
                    trailing={
                      decided[p.name] ? (
                        <span className="flex items-center gap-2 text-xs text-muted-foreground" data-testid={`part-${p.name}-decided`}>
                          {decided[p.name] === 'accepted' && <Check className="size-3.5" />}
                          {decided[p.name] === 'accepted' ? 'Accepted' : 'Skipped'}
                          <Button variant="ghost" size="sm" onClick={() => decide(p.name, undefined)} aria-label={`Undo ${p.title}`}>
                            Undo
                          </Button>
                        </span>
                      ) : (
                        <span className="flex flex-wrap gap-1">
                          {/* Basics holds the name and apiVersion every spec needs, so it cannot be left out. */}
                          {p.name !== 'basics' && (
                            <Button variant="ghost" size="sm" onClick={() => decide(p.name, 'skipped')} data-testid={`part-${p.name}-skip`}>
                              Skip
                            </Button>
                          )}
                          <Button variant="ghost" size="sm" onClick={() => setChanging(p)} data-testid={`part-${p.name}-change`}>
                            Change
                          </Button>
                          {p.status !== 'empty' && (
                            <Button variant="outline" size="sm" onClick={() => decide(p.name, 'accepted')} disabled={p.problems.length > 0} data-testid={`part-${p.name}-accept`}>
                              Accept
                            </Button>
                          )}
                        </span>
                      )
                    }
                  >
                    {status(p)}
                  </Row>
                ))}
              </Rows>
            )}
          </Section>
          {createProblems.length > 0 && (
            <Alert variant="destructive" className="mt-4" data-testid="builder-create-problems">
              <CircleAlert />
              <AlertTitle>The agent could not be created</AlertTitle>
              <AlertDescription>
                <ul className="list-disc pl-4">
                  {createProblems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </AlertDescription>
            </Alert>
          )}
        </div>
      </div>
      {changing && (
        <ChangePart
          part={changing}
          spec={spec}
          onClose={() => setChanging(null)}
          onSave={(patch) => {
            setSpec((s) => ({ ...s, ...patch }));
            decide(changing.name, 'accepted');
            setChanging(null);
          }}
        />
      )}
      <TryDraft open={trying} onOpenChange={setTrying} spec={finalSpec} create={createButton} />
    </PageLayout>
  );
}

/**
 * What a part holds, in a line a person can read: its text, the names of what it lists, or a count. Field names
 * (callersMayAddInstructions) are never shown; "4 cases" is, since a plain list name reads as words.
 */
function summary(p: DraftSection, spec: Spec): string {
  if (p.items.length) return p.items.map((i) => i.name).join(', ');
  const values = Object.keys(p.patch).map((k) => [k, spec[k] ?? p.patch[k]] as const);
  const text = values.filter(([, v]) => typeof v === 'string' && v).map(([, v]) => v as string);
  if (text.length) return text.join(' · ');
  const lists: [string, unknown][] = values.flatMap(([k, v]): [string, unknown][] => (Array.isArray(v) ? [[k, v]] : v && typeof v === 'object' ? Object.entries(v) : []));
  const named = lists.find(([k, v]) => /^[a-z]+$/.test(k) && Array.isArray(v) && v.length > 0);
  if (named) return `${(named[1] as unknown[]).length} ${named[0]}`;
  const set = values.filter(([, v]) => v !== null && v !== undefined && !(Array.isArray(v) && !v.length)).length;
  return set ? `${set} ${set === 1 ? 'setting' : 'settings'} drafted` : NOTHING;
}

function ChangePart({ part, spec, onClose, onSave }: { part: DraftSection; spec: Spec; onClose: () => void; onSave: (patch: Spec) => void }) {
  const keys = Object.keys(part.patch).length ? Object.keys(part.patch) : [part.name];
  const current = Object.fromEntries(keys.map((k) => [k, spec[k] ?? part.patch[k] ?? null]));
  // Instructions is one text: the brief when the agent works from a brief, else the instructions.
  const brief = typeof spec.brief === 'string' && spec.brief.trim() !== '' && (spec.promptMode === 'brief' || typeof spec.instructions !== 'string' || !spec.instructions);
  const textKey = brief ? 'brief' : 'instructions';
  const asText = TEXT_PARTS.has(part.name) && (spec[textKey] === undefined || typeof spec[textKey] === 'string');
  const [text, setText] = React.useState(asText ? String(spec[textKey] ?? '') : '');
  const [json, setJson] = React.useState<unknown>(current);
  return (
    <DetailSheet
      open
      onOpenChange={(o) => !o && onClose()}
      title={`Change: ${part.title}`}
      description="Your edit is kept as written: later drafts do not rewrite it. The draft stays unsaved."
      testId="builder-change"
      footerActions={
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={asText && !text.trim()}
            onClick={() => onSave(asText ? { [textKey]: text } : json && typeof json === 'object' && !Array.isArray(json) ? (json as Spec) : current)}
            data-testid="builder-change-save"
          >
            Save change
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        {asText ? (
          <FormField id="part-text" label={brief ? 'Brief' : part.title}>
            <Textarea id="part-text" rows={8} value={text} onChange={(e) => setText(e.target.value)} />
          </FormField>
        ) : (
          <FormField id="part-json" label={`${part.title} fields`} hint="To change tools, knowledge or helpers by name, ask in the chat, or edit them on the agent’s tabs after you create it.">
            <JsonInput id="part-json" value={json} onChange={setJson} rows={10} />
          </FormField>
        )}
        {part.problems.length > 0 && <p className="text-xs text-warning-text">Needs a change: {part.problems.map((p) => p.message).join(' ')}</p>}
      </div>
    </DetailSheet>
  );
}

const TOOL_STATE: Record<string, ChatToolState> = { ok: 'success', done: 'success', error: 'failed', failed: 'failed', blocked: 'gated', paused: 'gated', refused: 'gated' };

function TryDraft({ open, onOpenChange, spec, create }: { open: boolean; onOpenChange: (o: boolean) => void; spec: Spec; create: React.ReactNode }) {
  const [say, setSay] = React.useState('');
  const [asked, setAsked] = React.useState('');
  const [result, setResult] = React.useState<SpecTry | null>(null);
  const [error, setError] = React.useState('');
  const [busy, setBusy] = React.useState<AbortController | null>(null);
  async function run() {
    const ctl = new AbortController();
    setBusy(ctl);
    setAsked(say);
    setSay('');
    setResult(null);
    setError('');
    try {
      setResult(await trySpec(spec, say, ctl.signal));
    } catch (e) {
      if (!ctl.signal.aborted) setError(e instanceof ApiError && e.status === 503 ? 'The model is not answering. Nothing was saved; try again in a few minutes.' : e instanceof Error ? e.message : 'The try failed.');
    } finally {
      setBusy(null);
    }
  }
  return (
    <DetailSheet
      open={open}
      onOpenChange={onOpenChange}
      title="Try the draft"
      description="One message. Writes are blocked and nothing is saved."
      testId="builder-try-sheet"
      footerActions={
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Back
          </Button>
          {create}
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        {asked && <ChatBubble from="user">{asked}</ChatBubble>}
        {busy && <ChatThinking label="Running one turn of the draft…" />}
        {result?.events.map((ev, i) => {
          const type = String(ev.type);
          if (type === 'tool_call')
            return <ChatToolCall key={i} name={String(ev.name)} state={TOOL_STATE[String(ev.status)] ?? 'success'} input={null} detail={ev.access && ev.access !== 'read' ? 'Writes are blocked in a try' : 'Read only'} />;
          if (type === 'would_pause') return <p key={i} className="text-xs text-muted-foreground">In production the agent would stop here and ask for approval of {String(ev.tool ?? 'this step')}.</p>;
          if (type === 'handoff') return <p key={i} className="text-xs text-muted-foreground">The agent hands over to {String(ev.name ?? ev.target ?? 'another agent')}; a try does not run it.</p>;
          if (type === 'reply')
            return (
              <ChatBubble key={i} from="assistant">
                <ChatResponse text={String(ev.text ?? '')} renderCitation={() => null} />
              </ChatBubble>
            );
          return null;
        })}
        {error && (
          <Alert variant="destructive">
            <CircleAlert />
            <AlertTitle>Could not try the draft</AlertTitle>
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}
        <ChatPrompt value={say} onChange={setSay} onSubmit={run} canSubmit={say.trim().length > 0} streaming={!!busy} onStop={() => busy?.abort()} placeholder="Try a message a customer might send…" />
      </div>
    </DetailSheet>
  );
}
