'use client';

import * as React from 'react';
import { Link2, SearchX } from 'lucide-react';
import { toast } from 'sonner';

import { SourceKindIcon } from '@/components/knowledge/knowledge-meta';
import { DialogShell } from '@/components/shared/dialog-shell';
import { EmptyState } from '@/components/shared/empty-state';
import { LoadingButton } from '@/components/shared/loading-button';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { attachLine, holds } from '@/components/knowledge/attachable';
import { useAttachSources, useSourcesList } from '@/hooks/knowledge-queries';
import { useDebounced } from '@/hooks/use-debounced';
import { plural } from '@/lib/format';
import { cn } from '@/lib/utils';

/** How many sources one request lists; a team with more finds the others by searching. */
const PAGE = 50;

/**
 * Use an existing source: pick sources the team already has and attach them to a base. The service leaves out those
 * the base reads, searches the rest and gives their total.
 */
export function AttachSourcesDialog({ open, onOpenChange, kb, title = 'Use an existing source' }: { open: boolean; onOpenChange: (o: boolean) => void; kb: { id: string; name: string }; title?: string }) {
  const attach = useAttachSources(kb.id);
  const [search, setSearch] = React.useState('');
  const [picked, setPicked] = React.useState<string[]>([]);
  const asked = useDebounced(search.trim(), 250);
  const candidates = useSourcesList({ page: 1, pageSize: PAGE, search: asked || undefined, filters: { notInKb: [kb.id] } });
  React.useEffect(() => {
    if (open) {
      setPicked([]);
      setSearch('');
    }
  }, [open]);
  const rows = candidates.data?.data ?? [];
  const line = attachLine({ total: candidates.data?.pagination.total ?? 0, pageSize: PAGE, searching: !!asked });

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      size="md"
      title={title}
      description={`Your team’s sources that ${kb.name} does not read yet. What they have indexed can be searched as soon as you attach them.`}
      footer={
        <div className="flex w-full justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={attach.isPending}>
            Cancel
          </Button>
          <LoadingButton
            isLoading={attach.isPending}
            disabled={!picked.length}
            onClick={async () => {
              try {
                await attach.mutateAsync(picked);
                toast.success(`Attached ${plural(picked.length, 'source')}`, { description: 'Documents they have already indexed can be searched now.' });
                onOpenChange(false);
              } catch (e) {
                toast.error('Couldn’t attach', { description: (e as Error).message });
              }
            }}
          >
            {picked.length ? `Attach ${plural(picked.length, 'source')}` : 'Attach'}
          </LoadingButton>
        </div>
      }
    >
      <div className="flex flex-col gap-3">
        <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="e.g. lending policies" aria-label="Search sources" />
        {candidates.isPending ? (
          <p className="text-sm text-muted-foreground">Loading sources…</p>
        ) : candidates.isError ? (
          <div className="flex items-center gap-3 text-sm" role="alert">
            <p className="text-destructive-text">Couldn’t load the sources: {candidates.error.message}</p>
            <Button type="button" variant="outline" size="sm" onClick={() => void candidates.refetch()}>
              Try again
            </Button>
          </div>
        ) : rows.length === 0 ? (
          asked ? (
            <EmptyState icon={SearchX} title={`No source matches “${asked}”`} description="Try another word, or clear the search." action={{ label: 'Clear search', onClick: () => setSearch('') }} testId="attach-no-match" />
          ) : (
            <EmptyState icon={Link2} title="Nothing left to use" description={`${kb.name} already reads every source your team has. To bring in something new, choose another way from Add data source.`} testId="attach-none-left" />
          )
        ) : (
          <>
          <p className="text-xs text-muted-foreground" data-testid="attach-count">
            {line}
          </p>
          <div className="divide-y rounded-md border">
            {rows.map((s) => (
              <label key={s.id} htmlFor={`att-${s.id}`} className={cn('flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-accent/40', picked.includes(s.id) && 'bg-primary/5')}>
                <Checkbox id={`att-${s.id}`} checked={picked.includes(s.id)} onCheckedChange={(v) => setPicked((p) => (v ? [...p, s.id] : p.filter((x) => x !== s.id)))} />
                <SourceKindIcon kind={s.kind} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{s.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">{holds(s)}</span>
                </span>
              </label>
            ))}
          </div>
          </>
        )}
      </div>
    </DialogShell>
  );
}
