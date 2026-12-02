'use client';

import * as React from 'react';
import { Sparkles } from 'lucide-react';
import { toast } from 'sonner';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { NewerCopyNotice } from '@/components/shared/newer-copy-notice';
import { Row, Rows } from '@/components/shared/surface';
import { ALL_PARTS, draftSpec, partSummary, type DraftSection, type PartName, type Spec } from '@/hooks/agent-draft-queries';
import { useAgentSpec, useSaveSpecPatch, type SpecView } from '@/hooks/agent-spec-queries';
import { ApiError } from '@/lib/api/contract';

type Phase =
  | { kind: 'asking' }
  | { kind: 'drafting' }
  | { kind: 'proposed'; part: DraftSection; base: SpecView }
  | { kind: 'nothing' }
  | { kind: 'stale'; part: DraftSection }
  | { kind: 'limit'; at: string }
  | { kind: 'unavailable' }
  | { kind: 'failed'; message: string };

const clock = (iso: unknown) => (typeof iso === 'string' ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'the top of the hour');
const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/**
 * "Draft part" on an agent tab: asks the chat builder's drafter for one part of the saved agent, with the newest
 * spec as the draft and every other part accepted, so the drafter returns them as they are. Accept saves only that
 * part's keys onto the spec read at drafting time, with its version and digest: a save someone made meanwhile is
 * refused as stale and shown, never written over. The caller renders it only for a person who may edit the agent.
 */
export function DraftPartButton({ agentId, part, label, blockedReason }: { agentId: string; part: PartName; label: string; blockedReason?: string }) {
  const [open, setOpen] = React.useState(false);
  const [ask, setAsk] = React.useState('');
  const [phase, setPhase] = React.useState<Phase>({ kind: 'asking' });
  const [copyOpen, setCopyOpen] = React.useState(false);
  const spec = useAgentSpec(agentId);
  const save = useSaveSpecPatch(agentId);
  const stop = React.useRef<AbortController | null>(null);
  React.useEffect(() => {
    return () => stop.current?.abort();
  }, []);

  const close = (o: boolean) => {
    if (o) return setOpen(true);
    stop.current?.abort();
    setOpen(false);
    setPhase({ kind: 'asking' });
    setCopyOpen(false);
  };

  async function draft() {
    const ctl = new AbortController();
    stop.current = ctl;
    setPhase({ kind: 'drafting' });
    try {
      // The base is read now, so Accept saves against the copy the draft was made from.
      const base = (await spec.refetch()).data;
      if (!base) throw new Error('The agent could not be read.');
      const doc = base.spec as unknown as Spec;
      const description = String(doc.role || doc.name || label);
      const r = await draftSpec({ description, message: ask.trim(), draft: doc, accepted: ALL_PARTS.filter((p) => p !== part), skipped: [], agentId }, ctl.signal);
      const found = r.sections.find((s) => s.name === part);
      if (!found || found.status === 'unchanged' || Object.entries(found.patch).every(([k, v]) => same(v, doc[k]))) {
        setPhase(r.usage.partial ? { kind: 'limit', at: 'a few minutes' } : { kind: 'nothing' });
        return;
      }
      setPhase({ kind: 'proposed', part: found, base });
    } catch (e) {
      if (ctl.signal.aborted) setPhase({ kind: 'asking' });
      else if (e instanceof ApiError && e.status === 503) setPhase({ kind: 'unavailable' });
      else if (e instanceof ApiError && e.status === 429) setPhase({ kind: 'limit', at: clock(e.details?.retryAt) });
      else setPhase({ kind: 'failed', message: e instanceof Error ? e.message : 'The draft failed.' });
    } finally {
      if (stop.current === ctl) stop.current = null;
    }
  }

  async function accept(p: DraftSection, base: SpecView) {
    try {
      const saved = await save.mutateAsync({ base, patch: p.patch });
      toast.success(`Saved ${label.toLowerCase()} as v${saved.version}`, { description: 'Only this part changed.' });
      close(false);
      setAsk('');
    } catch (e) {
      if (e instanceof ApiError && e.code === 'stale_base') setPhase({ kind: 'stale', part: p });
      else setPhase({ kind: 'failed', message: e instanceof Error ? e.message : 'The save failed.' });
    }
  }

  const drafted = phase.kind === 'proposed' || phase.kind === 'stale' ? phase.part : null;
  const proposal = drafted && (
    <Rows testId="draft-part-proposal">
      <Row wrap title={drafted.title} description={partSummary(drafted, drafted.patch)} />
      {drafted.why && <p className="px-3 pb-2 text-xs text-muted-foreground" data-testid="draft-part-why">{drafted.why}</p>}
    </Rows>
  );

  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)} disabled={!!blockedReason} title={blockedReason ?? `Ask the chat builder to draft ${label.toLowerCase()} again`} data-testid={`draft-part-${part}`}>
        <Sparkles className="size-3.5" /> Draft part
      </Button>
      <DetailSheet
        open={open}
        onOpenChange={close}
        title={`Draft ${label.toLowerCase()}`}
        description="The chat builder drafts this part only. Nothing is saved until you press Accept."
        testId="draft-part-sheet"
        footerActions={
          phase.kind === 'proposed' ? (
            <>
              <Button variant="outline" onClick={() => setPhase({ kind: 'asking' })} data-testid="draft-part-discard">
                Discard
              </Button>
              <LoadingButton isLoading={save.isPending} loadingText="Saving…" disabled={drafted!.problems.length > 0} onClick={() => accept(phase.part, phase.base)} data-testid="draft-part-accept">
                Accept
              </LoadingButton>
            </>
          ) : phase.kind === 'drafting' ? (
            <Button variant="outline" onClick={() => stop.current?.abort()} data-testid="draft-part-stop">
              Stop
            </Button>
          ) : phase.kind !== 'stale' ? (
            <Button onClick={draft} disabled={!ask.trim()} data-testid="draft-part-go">
              Draft
            </Button>
          ) : null
        }
      >
        <div className="flex flex-col gap-4">
          <FormField id="draft-part-ask" label="What should change?" hint={`Say what ${label.toLowerCase()} should do differently. The other parts stay as they are.`}>
            <Textarea id="draft-part-ask" value={ask} onChange={(e) => setAsk(e.target.value)} disabled={phase.kind === 'drafting'} rows={3} data-testid="draft-part-input" />
          </FormField>
          {phase.kind === 'drafting' && (
            <p className="text-sm text-muted-foreground" role="status" data-testid="draft-part-drafting">
              Drafting {label.toLowerCase()}… This can take a minute.
            </p>
          )}
          {phase.kind === 'proposed' && (
            <>
              {proposal}
              {phase.part.problems.length > 0 && (
                <Alert variant="destructive" data-testid="draft-part-problems">
                  <AlertTitle>This draft needs a change before it can be saved</AlertTitle>
                  <AlertDescription>{phase.part.problems.map((p) => p.message).join(' ')}</AlertDescription>
                </Alert>
              )}
            </>
          )}
          {phase.kind === 'nothing' && (
            <Alert data-testid="draft-part-nothing">
              <AlertTitle>Nothing to change</AlertTitle>
              <AlertDescription>The drafter kept {label.toLowerCase()} as it is. Say more about what should change and draft again.</AlertDescription>
            </Alert>
          )}
          {phase.kind === 'stale' && (
            <NewerCopyNotice
              testId="draft-part-stale"
              title="Someone saved this agent while you drafted"
              copyOpen={copyOpen}
              onToggleCopy={() => setCopyOpen((o) => !o)}
              openLabel="Show the draft"
              closeLabel="Hide the draft"
              actions={
                <Button size="sm" onClick={draft} data-testid="draft-part-again">
                  Draft again
                </Button>
              }
            >
              Nothing was saved. Draft again to start from their version.
              {copyOpen && <div className="mt-2">{proposal}</div>}
            </NewerCopyNotice>
          )}
          {phase.kind === 'limit' && (
            <Alert data-testid="draft-part-limit">
              <AlertTitle>Drafting limit reached</AlertTitle>
              <AlertDescription>Nothing was saved. Try again after {phase.at}.</AlertDescription>
            </Alert>
          )}
          {phase.kind === 'unavailable' && (
            <Alert data-testid="draft-part-unavailable">
              <AlertTitle>Drafting is not available right now</AlertTitle>
              <AlertDescription>The model is not answering. Nothing was saved; change this part on the tab, or try again in a few minutes.</AlertDescription>
            </Alert>
          )}
          {phase.kind === 'failed' && (
            <Alert variant="destructive" data-testid="draft-part-failed">
              <AlertTitle>The draft did not finish</AlertTitle>
              <AlertDescription>{phase.message}</AlertDescription>
            </Alert>
          )}
        </div>
      </DetailSheet>
    </>
  );
}
