'use client';

import * as React from 'react';
import Link from 'next/link';
import { CheckCircle2, ChevronDown, ChevronRight } from 'lucide-react';

import { scheduleLabel } from '@/components/knowledge/knowledge-meta';
import { DialogShell } from '@/components/shared/dialog-shell';
import { DiscardDialog } from '@/components/shared/discard-dialog';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Stepper } from '@/components/shared/stepper';
import { ConnectAppList } from '@/components/sources/connect-app-list';
import { STRATEGY_LABEL } from '@/components/sources/ingest-meta';
import { SchedulePicker } from '@/components/sources/schedule-picker';
import { SourceScopeStep, useSourceScopePreview } from '@/components/sources/source-scope-step';
import { initialValues, valueErrors } from '@/components/sources/source-values';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { useApproveAiSteps, useCreateSource, useSourceKinds } from '@/hooks/knowledge-queries';
import { type AiSwitches, aiDefaults, createInput, firstSyncCalls, PIECES_HIGH, PIECES_LOW, sitePreset } from '@/lib/add-source';
import { connectSummary } from '@/lib/connect-app';
import { appPageHref } from '@/lib/app-links';
import { count, plural } from '@/lib/format';
import type { BaseSourceDefaults, Schedule, Source, SourceKindOption } from '@/lib/types/knowledge';

const STEPS = ['Choose an app', 'Set it up'] as const;
/** The split steps one of which every source has; the first a kind's defaults name is the one said in the dialog. */
const SPLITS = ['structure', 'fixed'] as const;

const kindKey = (k: SourceKindOption) => (k.type === 'tool' ? `${k.plugin}/${k.source}` : k.type);
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
const listed = (words: string[]) => (words.length < 3 ? words.join(' and ') : `${words.slice(0, -1).join(', ')} and ${words.at(-1)}`);

/** What the first sync asks of the model for the steps turned on: a range per passage, and one call per page for cards. */
function costLine(calls: ReturnType<typeof firstSyncCalls>, model: string, ai: AiSwitches): string {
  const perPassage = ai.questions || ai.drafts;
  if (!calls) return `${perPassage ? 'One model call per chunk for each step turned on' : 'One model call per page for its card'}${perPassage && ai.cards ? ', and one per page for its card' : ''}, on ${model}. How many there are is known after the first sync.`;
  const range = perPassage ? `about ${count(calls.low)} to ${count(calls.high)} model calls on ${model}, one per chunk for each step turned on, at ${PIECES_LOW} to ${PIECES_HIGH} chunks a page` : '';
  const cards = calls.cards ? `${plural(calls.cards, 'call')} ${perPassage ? '' : `on ${model} `}for the cards, one per page` : '';
  return `First sync: ${[range, cards].filter(Boolean).join(', and ')}.`;
}

/** How a new source's AI steps were approved once it exists: by its creator as owner, refused, or not asked for. */
export type AiApproval = { state: 'approved' } | { state: 'waiting'; reason: string } | { state: 'none' };

/**
 * Connect an app in two steps at one width. Choose an app lists every app that offers knowledge with its state and
 * its one next step, done in place, then Pushed by API. Set it up asks only what the chosen app needs: a name, what
 * to include with a live preview where the app offers one, the schedule and the AI steps, closed until opened. There
 * is no review step: one line above the button says what will be made. Reading, cleaning and split settings are not
 * here; a line says what applies and that Settings changes it. Create makes the source attached to `kb`, with its
 * first sync queued unless it is pushed, then asks the AI step approval when a step is on. A pushed source ends on a
 * screen that says it is ready and offers its page. Closing asks first only after something was entered.
 */
export function AddSourceWizard({
  open,
  onOpenChange,
  kb,
  onCreated,
  onOpenSource,
  website = false,
}: {
  /** Opens on the website's own form with no list of apps before it: Add data source's Website or sitemap. */
  website?: boolean;
  open: boolean;
  onOpenChange: (o: boolean) => void;
  kb: { id: string; name: string; sourceDefaults?: BaseSourceDefaults };
  /** `syncing` is true when the create queued the source's first sync. */
  onCreated: (source: Source, approval: AiApproval, syncing: boolean) => void;
  /** Opens the page of the pushed source just made, where its id, address and sample request are. */
  onOpenSource: (source: Source) => void;
}) {
  const create = useCreateSource();
  const approve = useApproveAiSteps();
  const kinds = useSourceKinds(open && website);
  const [step, setStep] = React.useState(1);
  const [kind, setKind] = React.useState<SourceKindOption | null>(null);
  const [values, setValues] = React.useState<Record<string, unknown>>({});
  const [name, setName] = React.useState('');
  const [schedule, setSchedule] = React.useState<Schedule>({ kind: 'manual' });
  const [ai, setAi] = React.useState<AiSwitches>({ questions: false, drafts: false, cards: false });
  const [aiOpen, setAiOpen] = React.useState(false);
  const [attempted, setAttempted] = React.useState(false);
  const [error, setError] = React.useState<string>();
  const [confirmClose, setConfirmClose] = React.useState(false);
  const [ready, setReady] = React.useState<Source | null>(null);
  const bodyRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (!open) return;
    setStep(1);
    setKind(null);
    setValues({});
    setName('');
    setSchedule({ kind: 'manual' });
    setAi({ questions: false, drafts: false, cards: false });
    setAiOpen(false);
    setAttempted(false);
    setError(undefined);
    setConfirmClose(false);
    setReady(null);
  }, [open]);
  React.useEffect(() => {
    bodyRef.current?.scrollTo({ top: 0 });
  }, [step]);

  const inputs = kind?.type === 'tool' ? (kind.inputs ?? {}) : {};
  const errors = valueErrors(inputs, values);
  // An empty required field is said once Create was pressed; a malformed value is said as it is typed.
  const blank = (v: unknown) => v === undefined || v === '' || (Array.isArray(v) && !v.length);
  const shownErrors = Object.fromEntries(Object.entries(errors).filter(([n]) => attempted || !blank(values[n])));
  const valid = Object.keys(errors).length === 0;
  const nameError = name.trim().length < 2 || name.trim().length > 80 ? 'Name it in 2 to 80 characters.' : undefined;
  const preview = useSourceScopePreview(kind, values, step === 2);
  const pushed = kind?.type === 'push';
  const busy = create.isPending || approve.isPending;
  // Input to lose: a name, or a field moved from what the app starts it with. Choosing an app alone is not input.
  const dirty = step === 2 && !!kind && (name.trim() !== '' || !same(values, kind.type === 'tool' ? initialValues(kind.inputs ?? {}) : {}));

  const close = (o: boolean) => {
    if (o) return onOpenChange(true);
    if (busy) return;
    if (dirty && !ready) return setConfirmClose(true);
    onOpenChange(false);
  };

  const choose = React.useCallback(
    (k: SourceKindOption) => {
      setKind((was) => {
        if (!was || kindKey(was) !== kindKey(k)) {
          setValues(k.type === 'tool' ? initialValues(k.inputs ?? {}) : {});
          setSchedule(k.defaults.schedule);
          setAi(aiDefaults(k));
          setAttempted(false);
          setError(undefined);
        }
        return k;
      });
      setStep(2);
    },
    [],
  );

  // The website's form opens at once, with its kind chosen, once per opening; a site that is off is said instead.
  const site = website && kinds.data ? sitePreset(kinds.data, { mayManageApps: !!kinds.data.find((k) => k.site)?.mayManage }) : undefined;
  const preset = React.useRef(false);
  React.useEffect(() => {
    if (!open) preset.current = false;
  }, [open]);
  React.useEffect(() => {
    if (!open || preset.current || !site?.kind) return;
    preset.current = true;
    choose(site.kind);
  }, [open, site?.kind, choose]);

  const submit = async () => {
    if (!kind) return;
    setAttempted(true);
    setError(undefined);
    if (!valid || nameError) return;
    try {
      const s = await create.mutateAsync({ input: createInput({ kind, name, values, schedule, ai, fileIds: [], base: kb.sourceDefaults }), sync: !pushed, kbIds: [kb.id] });
      let approval: AiApproval = { state: 'none' };
      if (ai.questions || ai.drafts || ai.cards) {
        try {
          await approve.mutateAsync(s.id);
          approval = { state: 'approved' };
        } catch (e) {
          approval = { state: 'waiting', reason: (e as Error).message };
        }
      }
      onCreated(s, approval, !pushed);
      if (pushed) setReady(s);
      else onOpenChange(false);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const units = pushed ? null : (preview.data?.willFetch ?? null);
  const calls = units === null ? null : firstSyncCalls(units, ai);
  const split = kind ? SPLITS.find((s) => kind.defaults.ingest.strategies.includes(s)) : undefined;
  const aiOn = [ai.questions && 'Likely questions', ai.drafts && 'FAQ drafts', ai.cards && 'Document cards'].filter(Boolean) as string[];
  const summary = kind && !nameError && valid ? connectSummary({ name: name.trim(), pushed: !!pushed, pages: kind.previews && preview.data ? { willFetch: preview.data.willFetch, found: preview.data.found } : null, schedule: scheduleLabel(schedule) }) : null;

  if (ready)
    return (
      <DialogShell
        open={open}
        onOpenChange={close}
        size="md"
        title={`${ready.name} is ready to receive items`}
        description="Nothing arrives until one of your systems sends an item."
        footer={
          <div className="flex w-full items-center justify-end gap-2">
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              Done
            </Button>
            <Button onClick={() => (onOpenChange(false), onOpenSource(ready))} data-testid="add-source-open-source">
              Open source
            </Button>
          </div>
        }
        data-testid="add-source-ready"
      >
        <Alert>
          <CheckCircle2 className="size-4" />
          <AlertTitle>Ready to receive items</AlertTitle>
          <AlertDescription>Its ID, the address to send to and a sample request are on the source’s page.</AlertDescription>
        </Alert>
      </DialogShell>
    );

  const footer = (
    <div className="flex w-full flex-wrap items-center justify-end gap-2">
      {error && (
        <p role="alert" className="mr-auto text-xs text-destructive-text" data-testid="add-source-error">
          {error}
        </p>
      )}
      <Button variant="outline" className={step === 2 && !error ? 'mr-auto' : undefined} onClick={() => close(false)} disabled={busy}>
        Cancel
      </Button>
      {step === 2 && (
        <>
          {!website && (
            <Button variant="outline" onClick={() => setStep(1)} disabled={busy}>
              Back
            </Button>
          )}
          <LoadingButton isLoading={busy} loadingText="Creating…" onClick={submit} data-testid="add-source-create">
            {pushed ? 'Create source' : 'Create and sync'}
          </LoadingButton>
        </>
      )}
    </div>
  );

  return (
    <>
      <DialogShell
        open={open}
        onOpenChange={close}
        size="lg"
        title={website ? 'Website or sitemap' : 'Connect an app'}
        description={website ? `The pages of a site, read into ${kb.name}.` : `An app your team uses, or your own systems, feeding ${kb.name}.`}
        headerExtra={website ? undefined : <Stepper steps={STEPS} current={step} className="pt-3" testId="add-source-stepper" />}
        footer={footer}
        bodyRef={bodyRef}
        panelClassName="sm:h-[min(44rem,90vh)]"
        data-testid="add-source-wizard"
      >
        {step === 1 && !website && <ConnectAppList open={open} onChoose={choose} />}
        {step === 1 && website && kinds.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
        {step === 1 && website && kinds.error && (
          <Alert variant="destructive" data-testid="add-source-site-error">
            <AlertTitle>Couldn’t load the website form</AlertTitle>
            <AlertDescription>{kinds.error.message}</AlertDescription>
          </Alert>
        )}
        {step === 1 && website && kinds.data && !site?.kind && (
          <Alert data-testid="add-source-site-off">
            <AlertTitle>Website is not available</AlertTitle>
            <AlertDescription>
              {site?.off?.message ?? 'This team may not add a website source.'}{' '}
              {site?.off?.action === 'turn_on' && site.off.plugin && (
                <Link href={appPageHref(`plugin:${site.off.plugin}`)} className="underline underline-offset-2">
                  Open its app
                </Link>
              )}
            </AlertDescription>
          </Alert>
        )}

        {step === 2 && kind && (
          <div className="flex flex-col gap-5">
            {kind.type === 'tool' && (
              <Alert data-testid="add-source-app">
                <CheckCircle2 className="size-4" />
                <AlertTitle>{kind.needsConnection ? `${kind.title} · connected` : kind.title}</AlertTitle>
                <AlertDescription>Choose what this knowledge base should read.</AlertDescription>
              </Alert>
            )}
            <FormField id="as-name" label="Name" error={attempted ? nameError : undefined}>
              <Input id="as-name" value={name} onChange={(e) => setName(e.target.value)} placeholder={pushed ? 'e.g. Shipment exceptions feed' : kind.site ? 'e.g. Published rate pages' : 'e.g. Claims wiki'} maxLength={80} aria-invalid={attempted && !!nameError} data-testid="add-source-name" />
            </FormField>
            {kind.type === 'tool' && <SourceScopeStep idPrefix="as" kind={kind} values={values} onChange={setValues} errors={shownErrors} valid={valid} preview={preview} />}
            {!pushed && (
              <FormField id="as-schedule" label="Schedule" hint="The first sync starts as soon as you create the source.">
                <SchedulePicker id="as-schedule" value={schedule} onChange={setSchedule} />
              </FormField>
            )}
            {!pushed && (
              <Collapsible open={aiOpen} onOpenChange={setAiOpen} className="rounded-md border" data-testid="add-source-ai">
                <CollapsibleTrigger className="flex w-full items-start gap-2 p-3 text-left text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
                  {aiOpen ? <ChevronDown className="mt-0.5 size-4 shrink-0" /> : <ChevronRight className="mt-0.5 size-4 shrink-0" />}
                  <span className="min-w-0">
                    <span className="block font-medium">Questions, FAQs and cards</span>
                    <span className="block text-xs text-muted-foreground">
                      {aiOn.length ? `${listed(aiOn)} ${aiOn.length === 1 ? 'is' : 'are'} on, and ${aiOn.length === 1 ? 'waits' : 'wait'} for the knowledge owner’s approval.` : 'All three are off. Nothing calls a model at a sync.'}
                    </span>
                  </span>
                </CollapsibleTrigger>
                <CollapsibleContent className="flex flex-col gap-4 border-t p-3">
                  <AiSwitch id="as-faq" label="Likely questions" hint="A model writes questions each chunk answers. They are searched; the chunk is returned and cited." checked={ai.questions} onChange={(v) => setAi({ ...ai, questions: v })} />
                  <AiSwitch id="as-faq-pairs" label="FAQ drafts" hint="A model drafts question-and-answer pairs. Each waits in Changes for a person to approve." checked={ai.drafts} onChange={(v) => setAi({ ...ai, drafts: v })} />
                  <AiSwitch id="as-cards" label="Document cards" hint="A model writes a short card for each document: what it covers and who it is for." checked={ai.cards} onChange={(v) => setAi({ ...ai, cards: v })} />
                  {aiOn.length > 0 && (
                    <div className="rounded-md border bg-muted/30 p-3 text-sm" data-testid="add-source-cost">
                      <p className="font-medium">Cost and approval</p>
                      <p className="mt-1 text-muted-foreground">
                        {costLine(calls, kind.defaults.ingest.model, ai)}{' '}
                        Later syncs ask only for what changed. Until the knowledge owner approves, syncs run without these steps.
                      </p>
                    </div>
                  )}
                </CollapsibleContent>
              </Collapsible>
            )}
            <p className="text-xs text-muted-foreground" data-testid="add-applies">
              {split ? `${STRATEGY_LABEL[split]}.` : 'Split as this kind of source starts.'} Change it in the source’s Settings once it is created.
            </p>
            {summary && (
              <p className="rounded-md border bg-muted/30 p-3 text-sm text-muted-foreground" data-testid="add-source-summary">
                {summary}
                {kind.site ? ' A site the team has not used before may need an admin’s approval before anything is read.' : ''}
              </p>
            )}
          </div>
        )}
      </DialogShell>
      <DiscardDialog open={confirmClose} onOpenChange={setConfirmClose} title="Discard this source?" description="Nothing has been saved. Closing now discards what you entered." onDiscard={() => onOpenChange(false)} testId="add-source-discard" />
    </>
  );
}

function AiSwitch({ id, label, hint, checked, onChange }: { id: string; label: string; hint: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <label htmlFor={id} className="text-sm font-medium">
          {label}
        </label>
        <p className="text-xs text-muted-foreground">{hint}</p>
      </div>
      <Switch id={id} checked={checked} onCheckedChange={onChange} />
    </div>
  );
}
