'use client';

import * as React from 'react';

import { SearchAddDialog } from '@/components/shared/search-add-dialog';
import { Badge } from '@/components/ui/badge';
import { useOptionSearch, type OptionSource } from '@/hooks/options-queries';
import type { Option } from '@/lib/types/query';

/**
 * The search-and-add dialog over a picker's `/options` source: the server searches and pages the choices, one is
 * chosen and shown before it is added. A choice already held is listed with that said and cannot be added again.
 */
export function OptionAddDialog({ source, held, open, onOpenChange, title, description, what, empty, onAdd, testId }: { source: OptionSource; held: readonly string[]; open: boolean; onOpenChange: (open: boolean) => void; title: string; description?: string; what: string; empty: string; onAdd: (id: string) => Promise<unknown> | void; testId: string }) {
  const [search, setSearch] = React.useState('');
  React.useEffect(() => {
    if (open) setSearch('');
  }, [open]);
  const found = useOptionSearch(source, search, open);
  const rows: Option[] = (found.data?.pages ?? []).flatMap((p) => p.data);
  const typed = search.trim();
  const query = { ...found, rows, searching: typed !== '' && found.isFetching && found.isPlaceholderData };
  const has = (o: Option) => held.includes(o.id);
  return (
    <SearchAddDialog
      open={open}
      onOpenChange={onOpenChange}
      title={title}
      description={description}
      searchLabel={`Search ${what}`}
      what={what}
      search={search}
      onSearchChange={setSearch}
      query={query}
      empty={empty}
      rowKey={(o) => o.id}
      rowTitle={(o) => o.label}
      rowDescription={(o) => o.hint}
      preview={(o) => (
        <div className="flex flex-col gap-2" data-testid={`${testId}-preview-body`}>
          <h3 className="text-sm font-semibold break-words">{o.label}</h3>
          {o.hint && <p className="text-sm break-words">{o.hint}</p>}
          {has(o) && <Badge variant="secondary" className="self-start">Already added</Badge>}
          {o.disabled && <p className="text-xs text-destructive-text">{o.disabled}</p>}
        </div>
      )}
      canAdd={(o) => !has(o) && !o.disabled}
      onAdd={async (o) => {
        await onAdd(o.id);
        onOpenChange(false);
      }}
      testId={testId}
    />
  );
}
