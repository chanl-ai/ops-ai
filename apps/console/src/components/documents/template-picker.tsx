'use client';

/** The two halves of starting a document: the list, blank first, and the chosen one with its title and pages. */
import * as React from 'react';
import { ArrowLeft, FileText, Plus, Presentation, Search } from 'lucide-react';

import { BrandTile } from '@/components/documents/library-card';
import { FormField } from '@/components/shared/form-field';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { Item, ItemContent, ItemDescription, ItemTitle } from '@/components/ui/item';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Skeleton } from '@/components/ui/skeleton';
import type { Template, TemplateRow } from '@/lib/types/written';
import { cn } from '@/lib/utils';

import { type TemplateAction, TemplateMenu } from './template-actions';
import { TemplatePreview } from './template-preview';

/** Its value in the list; a template's id is never this. */
const BLANK = 'blank';
const ROW = 'relative flex items-start rounded-lg ring-inset transition-colors hover:bg-accent/40 has-[[data-state=checked]]:bg-primary/10 has-[[data-state=checked]]:ring-1 has-[[data-state=checked]]:ring-primary has-[[role=radio]:focus-visible]:ring-2 has-[[role=radio]:focus-visible]:ring-ring';

/** The way back to the list, where only one half shows. */
function Back({ name, onBack }: { name: string; onBack: () => void }) {
  return (
    <div className="flex items-center gap-2 md:hidden">
      <Button type="button" variant="ghost" size="sm" onClick={onBack}>
        <ArrowLeft aria-hidden /> All templates
      </Button>
      <span className="truncate text-sm font-medium">{name}</span>
    </div>
  );
}

export function TemplateList({ rows, blank, onBlank, chosen, loading, error, onRetry, retrying, search, onSearch, onChoose, onAction, disabled }: { rows: TemplateRow[] | undefined; /** An empty document is chosen, and not a template. */ blank: boolean; onBlank: () => void; chosen: string | null; loading: boolean; error: unknown; onRetry: () => void; retrying: boolean; search: string; onSearch: (words: string) => void; onChoose: (row: TemplateRow) => void; onAction: (action: TemplateAction, row: TemplateRow) => void; disabled: boolean }) {
  const chosenRow = React.useRef<HTMLDivElement>(null);
  const listed = !!rows?.some((row) => row.id === chosen);
  // A template chosen by a link may stand below what the list shows.
  React.useEffect(() => {
    if (listed) chosenRow.current?.scrollIntoView({ block: 'nearest' });
  }, [listed, chosen]);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <FormField id="template-search" label="Search templates">
        <Input
          id="template-search"
          type="search"
          placeholder="e.g. Loan proposal"
          value={search}
          onChange={(e) => onSearch(e.target.value)}
          // Enter here searches; it does not make a document.
          onKeyDown={(e) => e.key === 'Enter' && e.preventDefault()}
          data-testid="template-search"
        />
      </FormField>
      <RadioGroup value={blank ? BLANK : (chosen ?? '')} onValueChange={(id) => { const row = rows?.find((r) => r.id === id); if (id === BLANK) onBlank(); else if (row) onChoose(row); }} disabled={disabled} aria-label="Templates" className="flex min-h-0 flex-1 flex-col gap-1">
        {/* Outside what scrolls and what loads: it is there however many templates there are, and when none can be read. */}
        <div className={ROW}>
          <Item asChild size="sm" className="min-w-0 flex-1 cursor-pointer flex-nowrap px-2">
            <label htmlFor="template-blank" data-testid="template-blank">
              <RadioGroupItem value={BLANK} id="template-blank" className="sr-only" />
              <span className="flex size-9 shrink-0 items-center justify-center rounded-md border bg-card" aria-hidden>
                <Plus className="size-4 text-muted-foreground" />
              </span>
              <ItemContent>
                <ItemTitle>Blank document</ItemTitle>
              </ItemContent>
            </label>
          </Item>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
          {loading ? (
            <div className="flex flex-col gap-2" role="status" aria-label="Loading templates">
              {[0, 1, 2].map((i) => (
                <div key={i} className="flex items-center gap-2.5 px-2 py-3">
                  <Skeleton className="size-9 rounded-md" />
                  <span className="flex flex-1 flex-col gap-2">
                    <Skeleton className="h-4 w-1/2" />
                    <Skeleton className="h-3 w-4/5" />
                  </span>
                </div>
              ))}
            </div>
          ) : error && !rows ? (
            <QueryError what="templates" onRetry={onRetry} retrying={retrying} error={error} />
          ) : !rows?.length ? (
            <ListEmpty icon={Search} noun="templates" filtered onClear={() => onSearch('')} description="" />
          ) : (
            <div className="flex flex-col gap-1">
              {rows.map((row) => (
                <div key={row.id} ref={row.id === chosen ? chosenRow : undefined} className={ROW}>
                  <Item asChild size="sm" className="min-w-0 flex-1 cursor-pointer flex-nowrap px-2">
                    <label htmlFor={`template-${row.id}`} data-testid={`template-${row.id}`}>
                      <RadioGroupItem value={row.id} id={`template-${row.id}`} className="sr-only" />
                      <BrandTile look={row.theme}>
                        {row.kind === 'deck' ? <Presentation className="size-4" aria-hidden /> : <FileText className="size-4" aria-hidden />}
                      </BrandTile>
                      <ItemContent className="min-w-0 wrap-anywhere">
                        <ItemTitle>{row.name}</ItemTitle>
                        <ItemDescription className="line-clamp-1 text-xs">{row.description}</ItemDescription>
                      </ItemContent>
                    </label>
                  </Item>
                  <TemplateMenu row={row} onAction={onAction} disabled={disabled} />
                </div>
              ))}
            </div>
          )}
        </div>
      </RadioGroup>
    </div>
  );
}

/** What an empty document asks for: its title, above the page it opens with. */
export function BlankDetail({ problem, title, onBack }: { problem: React.ReactNode; title: React.ReactNode; onBack: () => void }) {
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
      <Back name="Blank document" onBack={onBack} />
      {problem}
      {title}
      <div className="min-h-32 flex-1 overflow-hidden rounded-lg bg-muted px-2 pt-2" aria-hidden>
        <div className="light-page mx-auto h-full max-w-md rounded-t-lg border border-b-0 bg-card" />
      </div>
    </div>
  );
}

export function TemplateDetail({ name, template, error, onRetry, retrying, title, titleError, onTitle, options, onOptions, onBack, disabled }: { name: string | undefined; template: Template | undefined; error: unknown; onRetry: () => void; retrying: boolean; title: string; titleError: string | undefined; onTitle: (title: string) => void; options: string[]; onOptions: (options: string[]) => void; /** The way back to the list, where only one half shows. */ onBack: () => void; disabled: boolean }) {
  if (!name) return null;
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
      <Back name={name} onBack={onBack} />
      {error && !template ? (
        <QueryError what="this template" onRetry={onRetry} retrying={retrying} error={error} />
      ) : !template ? (
        <div className="flex flex-1 flex-col gap-3" role="status" aria-label={`Loading ${name}`}>
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-5 w-2/3" />
          <Skeleton className="min-h-64 w-full flex-1" />
        </div>
      ) : (
        <>
          {/* One row above the pages, which take what is left of the height. */}
          <div className="flex items-end gap-2">
            <FormField id="template-title" label="Title" error={titleError} className="min-w-0 flex-1">
              <Input id="template-title" placeholder="e.g. Offer for a second shop" value={title} onChange={(e) => onTitle(e.target.value)} aria-invalid={!!titleError} disabled={disabled} data-testid="template-title" />
            </FormField>
            {template.options.length > 0 && (
              <Popover>
                <PopoverTrigger asChild>
                  <Button type="button" variant="outline" disabled={disabled} data-testid="template-sections">
                    Sections
                    <span className="tabular-nums text-muted-foreground">
                      {options.length} of {template.options.length}
                    </span>
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="end" className="max-h-(--radix-popover-content-available-height) overflow-y-auto">
                  <fieldset disabled={disabled} className="flex flex-col gap-3">
                    <legend className="sr-only">Sections to include</legend>
                    {template.options.map((option) => (
                      <label key={option.id} htmlFor={`option-${option.id}`} className="flex items-start gap-2 text-sm">
                        <Checkbox id={`option-${option.id}`} checked={options.includes(option.id)} onCheckedChange={(on) => onOptions(on ? [...options, option.id] : options.filter((o) => o !== option.id))} className="mt-0.5" data-testid={`option-${option.id}`} />
                        <span>
                          {option.label}
                          {option.hint && <span className="block text-xs text-muted-foreground">{option.hint}</span>}
                        </span>
                      </label>
                    ))}
                  </fieldset>
                </PopoverContent>
              </Popover>
            )}
          </div>
          <div className="min-h-64 flex-1 overflow-x-hidden overflow-y-auto rounded-lg bg-muted p-2 [container-type:size]" tabIndex={0} role="group" aria-label={`${template.name}, its ${template.kind === 'deck' ? 'slides' : 'pages'}. What is missing stands in square brackets.`} data-testid="template-pages">
            {/* Wide enough to read; on a tall screen as wide as lets the first page be seen whole, by its paper. */}
            <div className={cn('mx-auto', template.kind !== 'deck' && (template.page?.size === 'Letter' ? 'max-w-[max(28rem,77cqh)]' : 'max-w-[max(28rem,70cqh)]'))}>
              <TemplatePreview key={`${template.id}:${template.version}:${options.join()}`} template={template} options={options} />
            </div>
          </div>
        </>
      )}
    </div>
  );
}
