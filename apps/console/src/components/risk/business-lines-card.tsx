'use client';

import * as React from 'react';
import { toast } from 'sonner';

import { QueryError } from '@/components/shared/query-states';
import { SettingCard } from '@/components/shared/setting/setting-card';
import { TagInput } from '@/components/shared/tag-input';
import { Skeleton } from '@/components/ui/skeleton';
import { useRiskBusinessLines, useSaveRiskBusinessLines } from '@/hooks/risk-queries';
import { BUSINESS_LINE_MAX, linesChanged, refuseBusinessLine } from '@/lib/risk-business-lines';

const TITLE = 'Business lines';
const DESCRIPTION = `A project’s business line is picked from this list once it has any. Each name is up to ${BUSINESS_LINE_MAX} characters.`;

/**
 * The team's business lines, which a new project picks from. They are a per-team policy, so a person who may change the
 * team's settings may edit them, on a sample install too: nothing here depends on the saved source. The page that
 * shows the card has already checked team.manage in this team, so the card holds no cell of its own.
 */
export function BusinessLinesCard() {
  const { lines: saved, known, query } = useRiskBusinessLines();
  const write = useSaveRiskBusinessLines();
  // The list being edited; null follows the saved list, so a save or a reload shows what the server holds.
  const [draft, setDraft] = React.useState<string[] | null>(null);
  const lines = draft ?? saved;

  if (query.isError) return <QueryError what="business lines" error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />;
  if (!known)
    return (
      <SettingCard id="business-lines" title={TITLE} description={DESCRIPTION}>
        <Skeleton className="h-9 w-full" />
      </SettingCard>
    );

  const save = async () => {
    if (!draft) return;
    try {
      await write.save(draft);
      const added = draft.filter((l) => !saved.includes(l));
      toast.success('Saved business lines', { description: added.length ? `New projects can use ${added.join(', ')}.` : undefined });
      setDraft(null);
    } catch (e) {
      toast.error('Couldn’t save business lines', { description: (e as Error).message });
    }
  };

  return (
    <SettingCard
      id="business-lines"
      title={TITLE}
      description={DESCRIPTION}
      onSave={save}
      saving={write.isPending}
      dirty={draft !== null && linesChanged(draft, saved)}
      saveLabel="Save business lines"
    >
      <div className="space-y-3">
        {lines.length === 0 && <p className="text-sm text-muted-foreground">No business lines yet. Projects are created without one until a line is added.</p>}
        <TagInput id="risk-business-lines" value={lines} onChange={setDraft} placeholder="Add a business line" validate={(typed) => refuseBusinessLine(typed, lines)} />
      </div>
    </SettingCard>
  );
}
