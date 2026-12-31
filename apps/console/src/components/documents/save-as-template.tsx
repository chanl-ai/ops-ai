'use client';

/** Saves a document as a template of the team, after showing what the template leaves out. */
import * as React from 'react';
import { CircleAlert } from 'lucide-react';
import { useRouter } from 'next/navigation';
import { toast } from 'sonner';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { SaveProblem } from '@/components/shared/save-problem';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { useSaveAsTemplate, useTemplate, useWrittenItem } from '@/hooks/written-queries';
import { goUnlessHeld } from '@/lib/leave';
import type { TemplateNow, TypedPlace } from '@/lib/types/written';
import { nameError } from '@/lib/validation/names';
import { leftOut } from '@/lib/written/left-out';

import { NO_NAME, TAKEN } from './template-actions';

/** Which values are still typed, in one line. */
function typedLine(places: TypedPlace[]): string {
  if (places.some((p) => p.name !== places[0]?.name)) return `Values are still typed in ${places.length} places`;
  return `${places[0]?.label} is still typed in ${places.length === 1 ? 'one place' : `${places.length} places`}`;
}

/** `before` stores what is still typed and stops the save when it cannot; `onShow` goes to words in a part of the open page. */
export function SaveAsTemplate({ item, open, onOpenChange, before, onShow, onCloseAutoFocus }: { item: { id: string; title: string }; open: boolean; onOpenChange: (open: boolean) => void; before?: () => Promise<boolean>; onShow?: (pieceId: string, words: string) => void; onCloseAutoFocus?: (e: Event) => void }) {
  const router = useRouter();
  const read = useWrittenItem(item.id, 0, open).data;
  const save = useSaveAsTemplate(item.id);
  const { reset } = save;
  const [name, setName] = React.useState(item.title);
  const [purpose, setPurpose] = React.useState('');
  const [wrong, setWrong] = React.useState<string>();
  const [typed, setTyped] = React.useState<TypedPlace[]>([]);
  // The team's template of this name, which a second press replaces.
  const [held, setHeld] = React.useState<TemplateNow | null>(null);
  const old = useTemplate(open ? held : null).data;
  const [busy, setBusy] = React.useState(false);
  const body = React.useRef<HTMLDivElement>(null);
  const going = React.useRef<TypedPlace | null>(null);

  React.useEffect(() => {
    if (!open) return;
    setName(item.title);
    setPurpose('');
    setWrong(undefined);
    setTyped([]);
    setHeld(null);
    reset();
  }, [open, item.title, reset]);

  const submit = async () => {
    const no = nameError(name, NO_NAME);
    setWrong(no);
    if (no || busy) return;
    setBusy(true);
    try {
      if (before && !(await before())) return void toast.error('Your last change is not saved yet', { description: 'Save it or settle it first, then save the template.' });
      const saved = await save.mutateAsync({
        name: name.trim(),
        // Left empty over a template there is, that one keeps what it says it is for.
        description: purpose.trim() || (held ? undefined : ''),
        confirm: typed.length > 0,
        replaces: held ? { id: held.id, baseVersion: held.version } : undefined,
      });
      const href = `/work/library?create=${encodeURIComponent(saved.id)}`;
      onOpenChange(false);
      toast.success(held ? `Replaced the template “${saved.name}”` : `Saved as the template “${saved.name}”`, { action: { label: 'See it', onClick: () => goUnlessHeld(href, () => router.push(href)) } });
    } catch (e) {
      const { status, code, details } = e as { status?: number; code?: string; details?: { places?: TypedPlace[] } & Partial<TemplateNow> };
      const now = details?.id ? (details as TemplateNow) : null;
      // A template keeps its kind, so one of another kind can only be named differently.
      if (code === 'name_taken' && now && now.kind === read?.kind) setHeld(now);
      else if (code === 'name_taken') setWrong(TAKEN);
      // Someone else changed it: this name is still its name, or is free again.
      if (code === 'template_changed') setHeld(now && now.name.toLowerCase() === name.trim().toLowerCase() ? now : null);
      if (status === 404) setHeld(null);
      if (code === 'literal_values') setTyped(details?.places ?? []);
      // The reason stands at the top, which a small window may have scrolled away.
      body.current?.scrollTo({ top: 0 });
    } finally {
      setBusy(false);
    }
  };

  const refused = save.error as { status?: number; code?: string } | null;
  const said = refused?.code === 'name_taken' || refused?.code === 'literal_values' || (refused?.code === 'template_changed' && !!held);
  const out = read && leftOut(read);
  /** The words around a value, with each fact by its label. */
  const around = (words: string) => words.replace(/\{(\w+)\}/g, (mark, fact: string) => (read?.fieldInfo?.[fact] ? `[${read.fieldInfo[fact].label || fact}]` : mark));

  return (
    <DialogShell
      open={open}
      onOpenChange={(to) => !busy && onOpenChange(to)}
      size="md"
      bodyRef={body}
      bodyClassName="flex flex-col gap-4"
      title="Save as template"
      description="Your team can start new documents from it. This document stays as it is."
      onSubmit={() => void submit()}
      onCloseAutoFocus={(e) => {
        const to = going.current;
        going.current = null;
        if (!to?.pieceId) return onCloseAutoFocus?.(e);
        e.preventDefault();
        onShow?.(to.pieceId, read?.fields?.[to.name] ?? '');
      }}
      footer={
        <>
          <Button type="button" variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <LoadingButton type="submit" isLoading={busy} loadingText="Saving…" data-testid="save-template">
            {held ? 'Replace' : typed.length ? 'Save anyway' : 'Save template'}
          </LoadingButton>
        </>
      }
    >
      {refused && !said && (refused.status === 403 || refused.status === 422 ? (
        <SaveProblem error={save.error} />
      ) : (
        <Alert variant="destructive" data-testid="save-template-failed">
          <CircleAlert className="size-4" aria-hidden />
          <AlertDescription>The template could not be saved. Nothing has changed, and what you typed is kept.</AlertDescription>
        </Alert>
      ))}
      {held && (
        <Alert data-testid="save-template-held">
          <CircleAlert className="size-4" aria-hidden />
          <AlertTitle className="wrap-anywhere">{refused?.code === 'template_changed' ? `${held.name} changed a moment ago` : `${held.name} already exists`}</AlertTitle>
          <AlertDescription className="min-w-0 justify-items-stretch">
            <p>Replace it, and your team starts from this one instead. Documents already made stay as they are. Or choose another name.</p>
            {!!old?.options.length && <p>The old one lets people choose its sections. This one will not.</p>}
          </AlertDescription>
        </Alert>
      )}
      {typed.length > 0 && !held && (
        <Alert data-testid="save-template-typed">
          <CircleAlert className="size-4" aria-hidden />
          <AlertTitle>{typedLine(typed)}</AlertTitle>
          <AlertDescription className="min-w-0 justify-items-stretch gap-2">
            <p>Your team will read it there. Change it, or save it anyway.</p>
            <ul className="flex min-w-0 flex-col gap-2">
              {typed.map((place, i) => (
                <li key={`${place.name}-${place.pieceId}-${i}`} className="flex items-start justify-between gap-3">
                  <span className="min-w-0 text-foreground wrap-anywhere">{around(place.words)}</span>
                  {onShow && place.pieceId && place.pieceId !== 'page' && (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      aria-label={`Show ${place.label}: ${around(place.words)}`}
                      onClick={() => {
                        going.current = place;
                        onOpenChange(false);
                      }}
                      data-testid="save-template-show"
                    >
                      Show
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          </AlertDescription>
        </Alert>
      )}
      <FormField id="template-name" label="Name" error={wrong}>
        <Input
          id="template-name"
          value={name}
          autoFocus
          disabled={busy}
          aria-invalid={!!wrong}
          placeholder="e.g. Equipment loan proposal"
          onChange={(e) => {
            setName(e.target.value);
            setWrong(undefined);
            setHeld(null);
          }}
          data-testid="template-name"
        />
      </FormField>
      <FormField id="template-purpose" label="What it is for" optional>
        <Input id="template-purpose" value={purpose} disabled={busy} maxLength={1000} placeholder="e.g. An offer to a small business: terms, costs and signatures" onChange={(e) => setPurpose(e.target.value)} data-testid="template-purpose" />
      </FormField>
      {!out ? (
        <Skeleton className="h-24 w-full" />
      ) : (
        <div className="flex flex-col gap-1.5" data-testid="template-left-out">
          <p className="text-sm font-medium">These become empty</p>
          {out.facts.length > 0 && (
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
              {out.facts.map((fact) => (
                <React.Fragment key={fact.name}>
                  <dt className="text-muted-foreground">{fact.label}</dt>
                  <dd className="truncate" title={fact.value}>
                    {fact.value}
                  </dd>
                </React.Fragment>
              ))}
            </dl>
          )}
          <p className="text-sm text-muted-foreground">
            {out.figures ? `${out.facts.length ? 'Also the' : 'The'} figures in tables and charts. ` : out.facts.length ? '' : 'Nothing in this document. '}
            {(out.figures || out.facts.length > 0) && 'Whoever starts from the template fills them in.'}
          </p>
          {out.pictures && <p className="text-sm text-muted-foreground">Pictures are left out, as they are private to you.</p>}
          <p className="text-sm text-muted-foreground">Everything else you typed goes into the template, and your team can read it.</p>
        </div>
      )}
    </DialogShell>
  );
}
