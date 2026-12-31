'use client';

import * as React from 'react';
import { Check, ChevronsUpDown, Loader2, Plus } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Command, CommandEmpty, CommandGroup, CommandItem, CommandInput, CommandList } from '@/components/ui/command';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { type OptionSource, useOptionSearch } from '@/hooks/options-queries';
import type { OptionsPage } from '@/lib/types/query';
import { cn } from '@/lib/utils';

/**
 * Not folded into entity-picker.tsx: that one is an add button with chips for the chosen values, which cannot sit in a
 * form row as a single field. This one is a combobox whose trigger shows the stored choice (the caller holds its
 * label), with a clear row (`noneLabel`), a custom option row, an error in the trigger and a label-linked id. Eight
 * form fields rely on those; both read the same `OptionSource` and search on the server.
 *
 * Pick one entity from an `/options` source: the search runs on the server as the person types and the list pages in
 * as it scrolls, so a team with hundreds of choices never loads them all. The trigger shows the chosen one's label,
 * which the caller already holds (a stored choice is shown by name, not looked up in a list). `noneLabel` adds a
 * first row that clears the choice; `add` a last row that adds the typed name when no option has it.
 */
export function SearchSelect<P extends OptionsPage = OptionsPage>({
  source,
  value,
  onChange,
  placeholder,
  searchPlaceholder = 'Search…',
  emptyText = 'Nothing matches.',
  noneLabel,
  renderOption,
  disabled,
  className,
  testId,
  id,
  ariaLabel,
  error,
  add,
}: {
  source: OptionSource<P>;
  value: { id: string; label: string } | null;
  onChange: (id: string, option: P['data'][number] | null) => void;
  placeholder: string;
  searchPlaceholder?: string;
  emptyText?: string;
  noneLabel?: string;
  renderOption?: (o: P['data'][number]) => React.ReactNode;
  disabled?: boolean;
  className?: string;
  testId?: string;
  /** The trigger's id, for a label that names it. */
  id?: string;
  ariaLabel?: string;
  /** Shown in the trigger in place of the choice when the first read failed. */
  error?: string;
  /** A trailing row that adds the typed name, offered when no option already has it. */
  add?: { label: (name: string) => string; noMatch: (name: string) => string; note?: string; onAdd: (name: string) => void };
}) {
  const [open, setOpen] = React.useState(false);
  const [search, setSearch] = React.useState('');
  const results = useOptionSearch(source, search, open);
  const options = (results.data?.pages ?? []).flatMap((p) => p.data);
  // A typed name no option carries (in any case) may be added, when the caller offers that.
  const typed = search.trim();
  const adding = !!add && !!typed && !results.isPending && !options.some((o) => o.label.toLowerCase() === typed.toLowerCase());
  const onScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 48 && results.hasNextPage && !results.isFetchingNextPage) void results.fetchNextPage();
  };
  const choose = (id: string, o: P['data'][number] | null) => {
    onChange(id, o);
    setOpen(false);
    setSearch('');
  };
  return (
    <Popover open={open} onOpenChange={(o) => (setOpen(o), o || setSearch(''))}>
      <PopoverTrigger asChild>
        <Button type="button" variant="outline" id={id} role="combobox" aria-expanded={open} aria-label={ariaLabel} disabled={disabled} className={cn('justify-between bg-card font-normal', className)} data-testid={testId}>
          {error ? (
            <span className="truncate text-destructive-text">{error}</span>
          ) : value ? (
            <span className="truncate">{value.label}</span>
          ) : (
            <span className="truncate text-muted-foreground">{placeholder}</span>
          )}
          <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-(--radix-popover-trigger-width) min-w-72 p-0" align="start">
        {/* Filtering is the server's: cmdk's own filter would hide rows the search already chose. */}
        <Command shouldFilter={false}>
          <CommandInput value={search} onValueChange={setSearch} placeholder={searchPlaceholder} data-testid={testId ? `${testId}-search` : undefined} />
          <CommandList onScroll={onScroll} className="max-h-72">
            {results.isPending ? (
              <div className="flex items-center gap-2 px-3 py-6 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" /> Searching…
              </div>
            ) : results.isError ? (
              <p className="px-3 py-6 text-sm text-destructive-text" role="alert" data-testid={testId ? `${testId}-error` : undefined}>
                Couldn’t search. Try again.
              </p>
            ) : (
              <>
                {adding ? (
                  options.length === 0 && <p className="px-3 pt-3 pb-1 text-sm text-muted-foreground">{add?.noMatch(search.trim())}</p>
                ) : (
                  <CommandEmpty>{emptyText}</CommandEmpty>
                )}
                <CommandGroup>
                  {noneLabel && !search && (
                    <CommandItem value="__none__" onSelect={() => choose('', null)}>
                      <Check className={cn('size-4 shrink-0', value ? 'opacity-0' : 'opacity-100')} />
                      {noneLabel}
                    </CommandItem>
                  )}
                  {options.map((o) => (
                    <CommandItem key={o.id} value={o.id} disabled={!!o.disabled} onSelect={() => choose(o.id, o)} data-testid={testId ? `${testId}-option-${o.id}` : undefined}>
                      <Check className={cn('size-4 shrink-0', value?.id === o.id ? 'opacity-100' : 'opacity-0')} />
                      {renderOption ? renderOption(o) : <span className="truncate">{o.label}</span>}
                    </CommandItem>
                  ))}
                  {adding && add && (
                    <CommandItem
                      value="__add__"
                      onSelect={() => {
                        add.onAdd(search.trim());
                        setOpen(false);
                        setSearch('');
                      }}
                      data-testid={testId ? `${testId}-add` : undefined}
                    >
                      <Plus className="size-4 shrink-0" />
                      {/* Wraps: the typed name is the point of the row, so it is never cut. */}
                      <span className="min-w-0 break-words">{add.label(search.trim())}</span>
                    </CommandItem>
                  )}
                </CommandGroup>
                {adding && add?.note && <p className="px-3 pb-2 text-xs text-muted-foreground">{add.note}</p>}
                {results.isFetchingNextPage && (
                  <div className="flex items-center gap-2 px-3 py-2 text-xs text-muted-foreground">
                    <Loader2 className="size-3 animate-spin" /> Loading more…
                  </div>
                )}
              </>
            )}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
