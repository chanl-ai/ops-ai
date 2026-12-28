'use client';

import * as React from 'react';
import { FileSearch, Pencil } from 'lucide-react';
import { toast } from 'sonner';

import { ProposedRead } from '@/components/files/proposed-read';
import { DocumentReadSection, hasCorrections, markOf, ReadsLine, ROW_INDENT, type ReadEdits } from '@/components/reviews/document-read';
import { DisabledReason } from '@/components/shared/disabled-reason';
import { EmptyState } from '@/components/shared/empty-state';
import { FieldRow } from '@/components/shared/field-row';
import { LoadingButton } from '@/components/shared/loading-button';
import { ConfidenceBadge } from '@/components/status-badges';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useCorrectFields } from '@/hooks/extraction-queries';
import { plural } from '@/lib/format';
import { asDocumentRead, fieldsToCheck, type ReadRow, readRows } from '@/lib/read-rows';
import { amountsBlock, citationSource, correctedRecords, FORM_FIELD } from '@/lib/read-state';
import type { Extraction } from '@/lib/types/extractions';
import { cn } from '@/lib/utils';

/**
 * The newest read's fields, or what to do when there is none. With `canEdit`, Edit fields turns the values into inputs
 * and Save sends each changed field as a correction; the value as read stays beside it.
 */
/** A read that found no fields: Detect matched none of the team's types. Says so, and offers to read it with a type. */
function NoFieldsRead({ onExtract, canExtract }: { onExtract: () => void; canExtract: boolean }) {
  return (
    <EmptyState
      icon={FileSearch}
      title="No fields were read"
      description="This file matched none of the team's document types. Extract again and choose its type."
      action={canExtract ? { label: 'Extract', onClick: onExtract } : undefined}
      testId="file-no-fields"
    />
  );
}

/** A read with no saved document type, for a person who reads masked values: the answer holds no fields at all. */
function ValuesHidden({ onExtract, canExtract }: { onExtract: () => void; canExtract: boolean }) {
  return (
    <EmptyState
      icon={FileSearch}
      title="Values are hidden for you"
      description="Your team hides personal data, and this read has no document type to say which fields hold it. Extract again and choose a document type."
      action={canExtract ? { label: 'Extract', onClick: onExtract } : undefined}
      testId="file-values-hidden"
    />
  );
}

export function FileFields({ latest, fileName, onExtract, canExtract, canEdit = false }: { latest: Extraction | null; fileName: string; onExtract: () => void; canExtract: boolean; canEdit?: boolean }) {
  const [editing, setEditing] = React.useState(false);
  const [edits, setEdits] = React.useState<ReadEdits>({});
  const save = useCorrectFields(latest?.fileId ?? '');
  if (!latest)
    return (
      <EmptyState
        icon={FileSearch}
        title="Not read yet"
        description="Extract reads the file with a document type and lists each field with its confidence and the text it came from."
        action={canExtract ? { label: 'Extract', onClick: onExtract } : undefined}
      />
    );
  if (latest.status === 'unreadable') return <EmptyState icon={FileSearch} title="No text could be read" description="The file has no text layer the reader could use. Scanned pages need OCR, which arrives with page images." />;
  // Before the checks below: a read answered without its fields is not one that found none.
  if (latest.status === 'done' && latest.valuesHidden) return <ValuesHidden onExtract={onExtract} canExtract={canExtract} />;
  // A proposed read names its own fields: they are edited and saved as a document type here, before any correction.
  if (latest.status === 'done' && latest.proposal) return <ProposedRead key={latest.id} read={latest} proposal={latest.proposal} fileName={fileName} />;
  if (latest.status === 'done' && !latest.schema?.length) return <NoFieldsRead onExtract={onExtract} canExtract={canExtract} />;
  const read = asDocumentRead(latest, fileName, editing);
  const changed = editing && hasCorrections(read, edits);
  const unread = editing ? amountsBlock(read, edits) : undefined;
  const submit = async () => {
    const next = correctedRecords(read, edits);
    const many = !!latest.records;
    const changes = next.flatMap((r, i) => Object.keys(edits[i] ?? {}).filter((k) => r.values[k] !== read.records[i].values[k]).map((key) => ({ key, value: r.values[key], record: many ? i : undefined })));
    try {
      await save.mutateAsync({ id: latest.id, changes });
      toast.success(changes.length === 1 ? 'Saved the correction' : `Saved ${changes.length} corrections`, { position: 'top-center', description: 'The value as read stays beside each one.' });
      setEdits({});
      setEditing(false);
    } catch (e) {
      toast.error('Couldn’t save the corrections', { description: (e as Error).message });
    }
  };
  return (
    <div className="flex flex-col gap-3">
      {canEdit && latest.status === 'done' && (
        <div className="flex flex-wrap items-center justify-end gap-2">
          {editing ? (
            <>
              <Button variant="outline" size="sm" onClick={() => (setEdits({}), setEditing(false))} disabled={save.isPending}>
                Cancel
              </Button>
              <DisabledReason reason={unread}>
                <LoadingButton size="sm" onClick={submit} isLoading={save.isPending} loadingText="Saving…" disabled={!changed || !!unread} data-testid="fields-save">
                  Save corrections
                </LoadingButton>
              </DisabledReason>
            </>
          ) : (
            <Button variant="outline" size="sm" onClick={() => setEditing(true)} data-testid="fields-edit">
              <Pencil className="size-4" /> Edit fields
            </Button>
          )}
        </div>
      )}
      <DocumentReadSection read={read} open={editing} edits={edits} onEdit={(record, key, text) => setEdits((x) => ({ ...x, [record]: { ...(x[record] ?? {}), [key]: text } }))} />
    </div>
  );
}

/** A group, a list or one of a list's rows in the side list: the line that names what sits under it. */
function SideHeading({ row }: { row: ReadRow }) {
  const rowCount = row.kind === 'list' ? (row.read?.rows?.length ?? 0) : null;
  return (
    <p className={cn('border-t border-border/40 py-1 text-xs text-muted-foreground first:border-t-0', ROW_INDENT[row.depth], row.kind !== 'row' && 'font-medium')} data-testid={`side-${row.kind}-${row.path}`}>
      {row.label}
      {rowCount !== null && ` · ${rowCount === 0 ? 'no rows' : plural(rowCount, 'row')}`}
      {row.kind === 'row' && row.page != null && ` · p. ${row.page}`}
    </p>
  );
}

/**
 * The newest read beside the page (Preview): one line per field with its value and confidence, the quote under it in
 * full on hover. Fields come in the type's order with groups and lists where they sit; a mark says which need a check.
 */
export function FileFieldList({ latest, onExtract, canExtract, selected, onSelect }: { latest: Extraction | null; onExtract: () => void; canExtract: boolean; selected?: string | null; onSelect?: (key: string) => void }) {
  const listRef = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (selected) listRef.current?.querySelector(`[data-testid="side-field-${CSS.escape(selected)}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [selected]);
  if (!latest || latest.status !== 'done') return <FileFields latest={latest} fileName="" onExtract={onExtract} canExtract={canExtract} />;
  // Before the check below, as in FileFields: a read answered without its fields is not one that found none.
  if (latest.valuesHidden) return <ValuesHidden onExtract={onExtract} canExtract={canExtract} />;
  if (!latest.schema?.length) return <NoFieldsRead onExtract={onExtract} canExtract={canExtract} />;
  const read = asDocumentRead(latest, '');
  if (!read.records.length) return null;
  const rows = readRows(read, 0);
  const check = fieldsToCheck(read, 0);
  return (
    <div ref={listRef} className="flex min-w-0 flex-col gap-2" data-testid="file-field-list">
      <p className="text-xs text-muted-foreground">
        {plural(read.schema.length, 'field')}
        {check ? ` · ${plural(check, 'field')} to check` : ''}
        {latest.records && latest.records.length > 1 ? ` · first of ${latest.records.length} records` : ''}
      </p>
      <div className="rounded-lg border px-3">
        {rows.map((row) => {
          if (row.kind !== 'field') return <SideHeading key={row.path} row={row} />;
          const scored = row.read;
          const value = scored?.value;
          const empty = value === null || value === undefined || value === '';
          const source = citationSource(scored?.citation);
          const fromForm = scored?.citation?.kind === FORM_FIELD;
          const mark = markOf(row);
          return (
            <div
              key={row.path}
              role="button"
              tabIndex={0}
              aria-pressed={selected === row.path}
              onClick={() => onSelect?.(row.path)}
              onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), onSelect?.(row.path))}
              className={cn('-mx-3 cursor-pointer border-t border-border/40 px-3 py-1 first:border-t-0 hover:bg-muted/50', selected === row.path && 'bg-primary/10', row.check && selected !== row.path && 'bg-warning/5')}
              data-testid={`side-field-${row.path}`}
              data-needs-review={row.check ? 'true' : 'false'}
            >
              <div className={ROW_INDENT[row.depth]}>
                <FieldRow
                  className="border-t-0 py-0"
                  label={row.label}
                  value={empty ? undefined : String(value)}
                  emptyHint={scored?.rejected ? `Read but rejected: ${String(scored.extractedValue ?? '')}` : latest.reason?.code === 'incomplete_reply' ? 'Not read' : 'Not on the page'}
                  adornment={
                    mark ? (
                      <Badge variant={mark.check ? 'outline' : 'secondary'} className={cn(mark.check && 'border-warning/50 text-warning-text')} data-testid={`side-mark-${row.path}`}>
                        {mark.label}
                      </Badge>
                    ) : empty ? null : scored?.corrected ? (
                      <Badge variant="secondary">Corrected</Badge>
                    ) : (
                      <ConfidenceBadge value={scored?.confidence} />
                    )
                  }
                  note={
                    (source || scored?.reads) && (
                      <>
                        {source && (
                          <p className={cn('truncate pb-1 text-xs text-muted-foreground', !fromForm && 'italic')} title={source}>
                            {scored?.citation?.page != null ? `p. ${scored.citation.page} · ` : ''}
                            {fromForm ? source : `“${source}”`}
                          </p>
                        )}
                        {scored?.reads && (
                          <p className="pb-1">
                            <ReadsLine reads={scored.reads} testId={`side-sides-${row.path}`} />
                          </p>
                        )}
                      </>
                    )
                  }
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
