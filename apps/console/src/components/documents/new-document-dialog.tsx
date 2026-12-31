'use client';

import * as React from 'react';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { SaveProblem } from '@/components/shared/save-problem';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { useDebounced } from '@/hooks/use-debounced';
import { isOffered, useCreateFromTemplate, useTemplate, useTemplates } from '@/hooks/written-queries';
import type { TemplateRow } from '@/lib/types/written';
import { nameError } from '@/lib/validation/names';

import { DeleteTemplate, RenameTemplate, type TemplateAction } from './template-actions';
import { BlankDetail, TemplateDetail, TemplateList } from './template-picker';

const NO_TITLE = 'Give the document a title.';

export function NewDocumentDialog({ open, onOpenChange, onCreate, creating, problem, onMade, from: first }: { open: boolean; onOpenChange: (open: boolean) => void; /** A blank document. */ onCreate: (title: string) => void; creating: boolean; problem: unknown; /** A document made from a template. */ onMade: (id: string) => void; /** The template chosen as it opens, instead of the first. */ from?: string }) {
  const [title, setTitle] = React.useState('');
  const [error, setError] = React.useState<string>();
  const [empty, setEmpty] = React.useState(false);
  const [search, setSearch] = React.useState('');
  const [chosen, setChosen] = React.useState<{ id: string; version: number; name: string } | null>(null);
  const [named, setNamed] = React.useState('');
  const [ticked, setTicked] = React.useState<string[]>([]);
  const [nameless, setNameless] = React.useState<string>();
  // On a narrow screen the list and the pages show one at a time.
  const [step, setStep] = React.useState<'list' | 'pages'>('list');
  const [gone, setGone] = React.useState<string>();
  // The template the title and ticks were filled from; a newer version of it keeps what was typed.
  const filled = React.useRef('');
  // The template to choose first, until it was chosen once: one that is gone since is not asked for again.
  const linked = React.useRef<string | undefined>(undefined);
  const [managed, setManaged] = React.useState<TemplateRow | null>(null);
  const [doing, setDoing] = React.useState<TemplateAction | null>(null);

  const offered = isOffered('listTemplates');
  const words = useDebounced(search.trim());
  const list = useTemplates(words, open);
  const rows = list.data?.data;
  const none = !!rows && !rows.length && !words && !chosen;
  const from = offered && !none;
  const picking = from && !empty;
  const detail = useTemplate(open && picking ? chosen : null);
  const template = detail.data;
  const make = useCreateFromTemplate();
  const { reset } = make;

  React.useEffect(() => {
    if (!open) return;
    setTitle('');
    setError(undefined);
    setEmpty(false);
    setSearch('');
    setChosen(null);
    setStep('list');
    setGone(undefined);
    setNameless(undefined);
    setDoing(null);
    filled.current = '';
    linked.current = first;
    reset();
  }, [open, first, reset]);

  React.useEffect(() => {
    if (!open || !rows || list.isFetching) return;
    const same = rows.find((r) => r.id === chosen?.id);
    // One further down than this page of the list is asked for as it was first saved.
    const want = linked.current;
    const start = rows.find((r) => r.id === want) ?? (want ? { id: want, version: 1, name: 'Template' } : rows[0]);
    if (!chosen && start) {
      linked.current = undefined;
      setChosen({ id: start.id, version: start.version, name: start.name });
    }
    else if (same && same.version !== chosen?.version) setChosen({ id: same.id, version: same.version, name: same.name });
  }, [open, rows, list.isFetching, chosen]);

  React.useEffect(() => {
    if (!template || filled.current === template.id) return;
    filled.current = template.id;
    setNamed(template.name);
    setTicked(template.options.filter((o) => o.on).map((o) => o.id));
  }, [template]);

  const refused = make.error as { status?: number; code?: string } | null;
  React.useEffect(() => {
    if (refused?.code !== 'not_found' || !chosen) return;
    setGone(chosen.name);
    setChosen(null);
    setStep('list');
    filled.current = '';
  }, [refused]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = () => {
    if (!picking) {
      const wrong = nameError(title, NO_TITLE);
      setError(wrong);
      if (wrong) setStep('pages');
      else if (!creating) onCreate(title.trim());
      return;
    }
    if (!template || make.isPending) return;
    const wrong = nameError(named, NO_TITLE);
    setNameless(wrong);
    setGone(undefined);
    if (wrong) return setStep('pages');
    // In the template's own order, so the same ticks always make the same request.
    make.mutate({ id: template.id, version: template.version, title: named.trim(), options: template.options.map((o) => o.id).filter((id) => ticked.includes(id)) }, { onSuccess: onMade });
  };

  const choose = (row: { id: string; version: number; name: string }) => {
    setEmpty(false);
    setChosen({ id: row.id, version: row.version, name: row.name });
    setGone(undefined);
    setNameless(undefined);
    make.reset();
  };
  const chooseBlank = () => {
    setEmpty(true);
    setGone(undefined);
    make.reset();
  };

  const act = (action: TemplateAction, row: TemplateRow) => {
    setManaged(row);
    setDoing(action);
  };
  const deleted = (id: string) => {
    setSearch('');
    if (chosen?.id === id) {
      setChosen(null);
      setStep('list');
      filled.current = '';
    }
    // Its button left with the row, and the dialog hands focus back only once it has gone.
    setTimeout(() => document.getElementById('template-search')?.focus(), 250);
  };

  const titleField = (
    <FormField id="document-title" label="Title" error={error} hint={offered && none ? 'There are no templates yet.' : undefined}>
      <Input
        id="document-title"
        value={title}
        // Beside the list the focus stays on the row, so the arrow keys go on to the next one.
        autoFocus={!from}
        disabled={creating}
        aria-invalid={!!error}
        placeholder="e.g. Site visit notes"
        onChange={(e) => {
          setTitle(e.target.value);
          setError(undefined);
        }}
        data-testid="document-title"
      />
    </FormField>
  );
  const blankProblem = problem ? <SaveProblem error={problem} /> : null;

  return (
    <>
      <DialogShell
        open={open}
        onOpenChange={onOpenChange}
        size={from ? 'xl' : 'sm'}
        panelClassName={from ? 'h-[85vh]' : undefined}
        bodyClassName="flex flex-col"
        title="New document"
        description={from ? 'Start from a template or a blank page.' : 'It opens blank, ready to type in.'}
        onSubmit={submit}
        footer={
          <div className="flex w-full justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            {from && step === 'list' && (
              <Button type="button" className="md:hidden" disabled={picking && !chosen} onClick={() => setStep('pages')} data-testid="template-next">
                Next
              </Button>
            )}
            {picking ? (
              <LoadingButton type="submit" className={step === 'list' ? 'hidden md:inline-flex' : undefined} isLoading={make.isPending} loadingText="Creating…" disabled={!template} data-testid="template-use">
                Use template
              </LoadingButton>
            ) : (
              <LoadingButton type="submit" className={from && step === 'list' ? 'hidden md:inline-flex' : undefined} isLoading={creating} loadingText="Creating…" data-testid="document-create">
                Create
              </LoadingButton>
            )}
          </div>
        }
      >
        {from ? (
          <div className="flex min-h-0 flex-1 flex-col gap-3">
            {gone && (
              <Alert variant="destructive">
                <AlertDescription>{gone} is no longer offered. Nothing was made. Choose another template.</AlertDescription>
              </Alert>
            )}
            {refused?.code === 'template_changed' && (
              <Alert>
                <AlertTitle>This template changed</AlertTitle>
                <AlertDescription>It was loaded again. Your title and what you ticked are kept. Look it over, then use it.</AlertDescription>
              </Alert>
            )}
            {refused?.status === 403 ? (
              <SaveProblem error={make.error} />
            ) : refused && refused.code !== 'template_changed' && refused.code !== 'not_found' ? (
              <Alert variant="destructive">
                <AlertDescription>The document could not be made. Nothing was saved. Your choice, title and ticks are kept.</AlertDescription>
              </Alert>
            ) : null}
            <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-1 gap-6 md:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] lg:grid-cols-[20rem_minmax(0,1fr)]">
              <div className={step === 'pages' ? 'hidden min-h-0 md:flex md:flex-col' : 'flex min-h-0 flex-col'}>
                <TemplateList rows={rows} blank={empty} onBlank={chooseBlank} chosen={chosen?.id ?? null} loading={list.isPending} error={list.error} onRetry={() => void list.refetch()} retrying={list.isFetching} search={search} onSearch={setSearch} onChoose={choose} onAction={act} disabled={make.isPending || creating} />
              </div>
              <div className={step === 'list' ? 'hidden min-h-0 md:flex md:flex-col' : 'flex min-h-0 flex-col'}>
                {empty ? (
                  <BlankDetail problem={blankProblem} title={titleField} onBack={() => setStep('list')} />
                ) : (
                  <TemplateDetail name={chosen?.name} template={template} error={detail.error} onRetry={() => void detail.refetch()} retrying={detail.isFetching} title={named} titleError={nameless} onTitle={(to) => { setNamed(to); setNameless(undefined); }} options={ticked} onOptions={setTicked} onBack={() => setStep('list')} disabled={make.isPending} />
                )}
              </div>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {blankProblem}
            {titleField}
          </div>
        )}
      </DialogShell>
      {/* Beside the dialog and not in it: a form sent in one of these would send the form around it too. */}
      {managed && (
        <>
          <RenameTemplate
            row={managed}
            open={open && doing === 'rename'}
            onOpenChange={(to) => !to && setDoing(null)}
            onRenamed={(saved) => {
              if (chosen?.id !== saved.id) return;
              setChosen({ id: saved.id, version: saved.version, name: saved.name });
              if (named === managed.name) setNamed(saved.name);
            }}
          />
          <DeleteTemplate row={managed} open={open && doing === 'delete'} onOpenChange={(to) => !to && setDoing(null)} onDeleted={deleted} />
        </>
      )}
    </>
  );
}
