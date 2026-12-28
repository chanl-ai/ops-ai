'use client';

import * as React from 'react';
import Link from 'next/link';
import { Check, FileText } from 'lucide-react';

import { EmailPreview } from '@/components/shared/email-preview';
import { Row, Rows } from '@/components/shared/surface';
import { TextCell } from '@/components/shared/table-cells';
import { ConfidenceBadge } from '@/components/status-badges';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { InputGroup, InputGroupAddon, InputGroupInput, InputGroupText } from '@/components/ui/input-group';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { pct } from '@/lib/format';
import { fieldsToCheck, type ReadRow, readRows } from '@/lib/read-rows';
import { amountsBlock, amountTyped, citationSource, FORM_FIELD, requiredFieldsBlock } from '@/lib/read-state';
import type { DocumentRead, FieldRead, FieldReads, ReadField, ReplyPreview } from '@/lib/types/domain';
import { cn } from '@/lib/utils';

/** A reviewer's corrections, by record index then field key, as typed. */
export type ReadEdits = Record<number, Record<string, string>>;
/** Key fields a reviewer has confirmed, by record index. */
export type ReadConfirmed = Record<number, string[]>;

/** How many key fields are still to confirm across the records; 0 when the type marks none. */
export function keyFieldsLeft(read: DocumentRead, confirmed: ReadConfirmed): number {
  const keys = read.schema.filter((f) => f.keyField).map((f) => f.key);
  return read.records.reduce((n, _, i) => n + keys.filter((k) => !confirmed[i]?.includes(k)).length, 0);
}

/** What Approve waits for while key fields are unconfirmed ("confirm 2 key fields first"); undefined when nothing does. */
export function keyFieldsBlock(read: DocumentRead | null | undefined, confirmed: ReadConfirmed): string | undefined {
  const left = read ? keyFieldsLeft(read, confirmed) : 0;
  return left ? `confirm ${left === 1 ? '1 key field' : `${left} key fields`} first` : undefined;
}

/** Key-field confirmations and the way to toggle one, passed together. */
export interface ReadChecks {
  confirmed: ReadConfirmed;
  onConfirm: (record: number, key: string) => void;
}

/** The key-field confirmations of the open review, cleared when another review opens. */
export function useReadConfirmations(reviewId: string | undefined): ReadChecks {
  const [confirmed, setConfirmed] = React.useState<ReadConfirmed>({});
  React.useEffect(() => {
    setConfirmed({});
  }, [reviewId]);
  const onConfirm = React.useCallback(
    (record: number, key: string) => setConfirmed((c) => ({ ...c, [record]: c[record]?.includes(key) ? c[record].filter((k) => k !== key) : [...(c[record] ?? []), key] })),
    [],
  );
  return { confirmed, onConfirm };
}

const shown = (v: unknown) => (v === null || v === undefined ? '' : String(v));

const isMoney = (field: ReadField | undefined) => field?.type === 'money';

/** A field's value as the reviewer reads and types it: money to two decimals, a rate with its percent sign, everything else as it is. */
function asText(field: ReadField | undefined, v: unknown): string {
  if (isMoney(field) && typeof v === 'number') return v.toFixed(2);
  if (field?.type === 'rate' && typeof v === 'number') return `${v}%`;
  return shown(v);
}

/** Everything Approve waits for: the required fields, amounts that are amounts, then the key fields. */
export function approveBlock(read: DocumentRead | null | undefined, confirmed: ReadConfirmed, edits: ReadEdits): string | undefined {
  return requiredFieldsBlock(read, edits) ?? amountsBlock(read, edits) ?? keyFieldsBlock(read, confirmed);
}

/** True when any typed value differs from what was read. */
export function hasCorrections(read: DocumentRead, edits: ReadEdits): boolean {
  const byKey = new Map(read.schema.map((f) => [f.key, f]));
  return read.records.some((r, i) => Object.entries(edits[i] ?? {}).some(([k, text]) => text !== asText(byKey.get(k), r.values[k])));
}

/** Where a field came from: its page and quote, or the form field it was typed into. `onOpen` is the slot for opening the document at that spot; without it the source is text. */
function SourceCell({ citation, onOpen }: { citation: FieldRead['citation']; onOpen?: () => void }) {
  const source = citationSource(citation);
  if (!citation || (citation.page == null && !source)) return <span className="text-xs text-muted-foreground">—</span>;
  const text = (
    <>
      {citation.page != null && <span className="shrink-0 tabular-nums">p. {citation.page}</span>}
      {source && (citation.kind === FORM_FIELD ? <span className="min-w-0 break-words">{source}</span> : <span className="min-w-0 break-words italic">“{source}”</span>)}
    </>
  );
  return onOpen ? (
    <button type="button" onClick={onOpen} className="flex max-w-full items-baseline gap-1.5 text-left text-xs text-muted-foreground underline-offset-2 hover:underline">
      {text}
    </button>
  ) : (
    <span className="flex max-w-full items-baseline gap-1.5 text-xs text-muted-foreground" title={source ?? undefined}>
      {text}
    </span>
  );
}

/** Words for how documents-service marked a value a person must check; a status it adds later is shown as it is written. */
const STATUS_WORDS: Record<string, string> = {
  rejected: 'Broke a rule',
  disagreed: 'Readers disagree',
  judged: 'Judge chose',
  one_reader: 'One reader',
  not_on_page: 'Not on the page',
};
/** Statuses that need no mark of their own: the value was read plainly or a person settled it. */
const QUIET_STATUS = ['found', 'confirmed', 'corrected'];
/** A row's indent by depth; whole classes so Tailwind finds them. */
export const ROW_INDENT = ['', 'pl-4', 'pl-8', 'pl-12'];

/** What a row's mark says: why it needs a check, or that the judge settled it; none for a value read plainly. */
export function markOf(row: ReadRow): { label: string; check: boolean } | null {
  if (row.check) return { label: row.status && !QUIET_STATUS.includes(row.status) ? (STATUS_WORDS[row.status] ?? row.status.replace(/_/g, ' ')) : 'Check', check: true };
  if (row.status === 'judged') return { label: STATUS_WORDS.judged, check: false };
  return null;
}

const sideText = (v: unknown) => (v === null || v === undefined ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v));

/** What each reader read of a value the readers disagreed on, and what the judge chose. */
export function ReadsLine({ reads, testId }: { reads: FieldReads | null | undefined; testId: string }) {
  if (!reads) return null;
  const sides = [
    ['First reader', reads.first],
    ['Second reader', reads.second],
    ...(reads.judge === null || reads.judge === undefined ? [] : [['Judge', reads.judge]]),
  ];
  return (
    <span className="text-xs break-words text-muted-foreground" data-testid={testId}>
      {sides.map(([name, v]) => `${name}: ${sideText(v)}`).join(' · ')}
      {reads.doubts?.length ? ` · ${reads.doubts.join(', ')}` : ''}
    </span>
  );
}

function RecordTable({
  read,
  tabbed,
  index,
  editing,
  edits,
  onEdit,
  onOpenSource,
  confirmed = [],
  onConfirm,
}: {
  read: DocumentRead;
  index: number;
  editing: boolean;
  edits: Record<string, string>;
  onEdit: (key: string, text: string) => void;
  confirmed?: string[];
  onConfirm?: (key: string) => void;
  onOpenSource?: (field: string) => void;
  tabbed?: boolean }) {
  const record = read.records[index];
  const corrected = read.corrected?.[index];
  // The type's own order, with a group's fields and a list's rows where they sit; a mark on each row says what needs a check.
  const rows = readRows(read, index);
  const title = shown(record.values.name) || `Record ${index + 1}`;
  // The currency a money field is in, when the read has one; never a guessed code.
  const currency = shown(record.values.currency) || null;
  const sources = read.sources ?? [];
  const keyFields = read.schema.filter((f) => f.keyField);
  const confirmedCount = keyFields.filter((f) => confirmed.includes(f.key)).length;
  // Accept all takes the values nobody has to confirm one by one or check.
  const acceptable = rows.filter((r) => r.kind === 'field' && r.depth === 0 && !r.check && !r.field?.keyField).length;
  const [accepted, setAccepted] = React.useState(false);
  const columns = 3 + sources.length;
  const renderLeaf = (row: ReadRow) => {
    const f = row.field as ReadField;
    const scored = row.read;
    // Edits, corrections and the key-field Confirm are keyed by the type's top-level fields; a group's fields and a list's cells are read-only.
    const top = row.depth === 0;
    const asRead = asText(f, top ? record.values[row.key] : scored?.value);
    const text = top ? (edits[row.key] ?? asRead) : asRead;
    const editable = editing && top;
    const badAmount = editable && text !== asRead && !amountTyped(f, text);
    const fixed = top && (editing ? text !== asRead : corrected !== undefined && asText(f, corrected[row.key]) !== asRead);
    // Nothing read means nothing to be confident about: the row says so and shows no confidence.
    const missing = asRead === '';
    const mark = markOf(row);
    const id = top ? row.key : row.path;
    const source = <SourceCell citation={scored?.citation ?? null} onOpen={onOpenSource ? () => onOpenSource(row.path) : undefined} />;
    return (
      <TableRow key={row.path} data-testid={`read-field-${index}-${id}`} data-needs-review={row.check ? 'true' : 'false'} className={cn(row.check && 'bg-warning/5')}>
        <TableCell className={cn('align-top text-sm whitespace-normal', ROW_INDENT[row.depth])}>
          {/* The label is quieter than the value; confidence is a small badge, and a value to check says why. */}
          <span className="flex flex-col gap-1.5">
            <span className="text-muted-foreground">{f.label}</span>
            <span className="flex flex-wrap items-center gap-1.5">
              {!missing && !scored?.corrected && <ConfidenceBadge value={scored?.confidence} />}
              {/* A read no model reply answered: the fields a person must type say so. */}
              {top && read.reason && f.required && (
                <Badge variant="outline" className="w-fit" data-testid={`read-required-${index}-${f.key}`}>
                  Required
                </Badge>
              )}
              {mark && (
                <Badge variant={mark.check ? 'outline' : 'secondary'} className={cn('w-fit', mark.check && 'border-warning/50 text-warning-text')} data-testid={`read-mark-${index}-${id}`}>
                  {mark.label}
                </Badge>
              )}
              {scored?.conflict && (
                <Badge variant="outline" className="w-fit border-destructive/50 text-destructive-text" data-testid={`read-differs-${index}-${id}`}>
                  Differs
                </Badge>
              )}
              {top && f.keyField && onConfirm && (
                <Button
                  type="button"
                  size="sm"
                  variant={confirmed.includes(f.key) ? 'secondary' : 'outline'}
                  className="h-6 px-2 text-xs"
                  aria-pressed={confirmed.includes(f.key)}
                  onClick={() => onConfirm(f.key)}
                  data-testid={`read-confirm-${index}-${f.key}`}
                >
                  {confirmed.includes(f.key) ? (
                    <>
                      <Check className="size-3" /> Confirmed
                    </>
                  ) : (
                    'Confirm'
                  )}
                </Button>
              )}
            </span>
            {row.check && row.reason && <span className="text-xs text-muted-foreground">{row.reason}</span>}
            <ReadsLine reads={scored?.reads} testId={`read-sides-${index}-${id}`} />
          </span>
        </TableCell>
        <TableCell className="align-top whitespace-normal">
          {editable ? (
            isMoney(f) && currency ? (
              // An amount with its currency after it, as money() writes it; with none read, the bare amount.
              <InputGroup className="h-8 min-w-36">
                <InputGroupInput value={text} onChange={(e) => onEdit(f.key, e.target.value)} inputMode="decimal" aria-invalid={badAmount || undefined} aria-label={`${f.label} for ${title}`} className="tabular-nums" data-testid={`read-input-${index}-${f.key}`} />
                <InputGroupAddon align="inline-end">
                  <InputGroupText>{currency}</InputGroupText>
                </InputGroupAddon>
              </InputGroup>
            ) : (
              <Input value={text} onChange={(e) => onEdit(f.key, e.target.value)} inputMode={isMoney(f) ? 'decimal' : undefined} aria-invalid={badAmount || undefined} aria-label={`${f.label} for ${title}`} className={cn('h-8 min-w-36', isMoney(f) && 'tabular-nums')} data-testid={`read-input-${index}-${f.key}`} />
            )
          ) : (
            <span className="text-sm break-words">{fixed ? asText(f, corrected?.[row.key]) : asRead || <span className="text-muted-foreground">{scored?.rejected ? `Read but rejected: ${shown(scored.extractedValue)}` : read.reason ? 'Not read' : 'Not on the page'}</span>}</span>
          )}
          {badAmount && (
            <span className="mt-1 block text-xs text-destructive-text" role="alert" data-testid={`read-amount-${index}-${id}`}>
              This is not an amount that can be read. Type it in figures, such as 1250.50.
            </span>
          )}
          {fixed && (
            <span className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground" data-testid={`read-corrected-${index}-${id}`}>
              <Badge variant="secondary">Corrected</Badge> read as {asRead ? `“${asRead}”` : 'nothing'}
            </span>
          )}
          {/* On a phone the source sits under the value; from sm up it has its own column. */}
          <span className="mt-1.5 block sm:hidden">{source}</span>
        </TableCell>
        <TableCell className="hidden align-top whitespace-normal sm:table-cell">{source}</TableCell>
        {sources.map((name) => (
          // Each source's own value beside the one the read kept, so a disagreement is read, not guessed.
          <TableCell key={name} className="hidden align-top text-sm whitespace-normal sm:table-cell" data-testid={`read-source-${index}-${id}-${name}`}>
            {scored?.bySource && name in scored.bySource ? asText(f, scored.bySource[name]) || '—' : <span className="text-muted-foreground">—</span>}
          </TableCell>
        ))}
      </TableRow>
    );
  };
  // A group, a list or one of its rows: a line that names what sits under it.
  const renderHeading = (row: ReadRow) => {
    const rowCount = row.kind === 'list' ? (row.read?.rows?.length ?? 0) : null;
    return (
      <TableRow key={row.path} data-testid={`read-${row.kind}-${index}-${row.path}`} className="bg-muted/30">
        <TableCell colSpan={columns} className={cn('text-sm', ROW_INDENT[row.depth], row.kind !== 'row' && 'font-medium')}>
          <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
            <span className="shrink-0">{row.label}</span>
            {rowCount !== null && <span className="shrink-0 text-xs font-normal text-muted-foreground">{rowCount === 0 ? 'No rows' : rowCount === 1 ? '1 row' : `${rowCount} rows`}</span>}
            {row.kind === 'row' && row.page != null && <span className="shrink-0 text-xs font-normal tabular-nums text-muted-foreground">p. {row.page}</span>}
            {/* A long quote takes the rest of the line, drops to its own line on a phone, is cut at the row's width and opens whole in a popover. */}
            {row.kind === 'row' && row.quote && <TextCell className="min-w-40 max-w-full flex-1 text-xs font-normal text-muted-foreground italic">{`“${row.quote}”`}</TextCell>}
          </span>
        </TableCell>
      </TableRow>
    );
  };
  return (
    <div className="flex flex-col gap-2 rounded-lg border p-3" data-testid={`read-record-${index}`}>
      {/* Under a tab the tab names the record already. */}
      {!tabbed && <p className="text-sm font-medium">{title}</p>}
      {(keyFields.length > 0 || (onConfirm && acceptable > 0)) && (
        // The document type marks key fields: each is confirmed on its own, and Approve waits for them.
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {keyFields.length > 0 && (
            <span className="font-medium" data-testid={`read-key-fields-${index}`}>
              Key fields: confirm each ({confirmedCount} of {keyFields.length})
            </span>
          )}
          {onConfirm && acceptable > 0 && (
            <Button type="button" size="sm" variant={accepted ? 'secondary' : 'outline'} className="ml-auto h-7" onClick={() => setAccepted((a) => !a)} aria-pressed={accepted} data-testid={`read-accept-others-${index}`}>
              {accepted ? (
                <>
                  <Check className="size-3.5" /> Accepted
                </>
              ) : (
                `Accept all ${acceptable}`
              )}
            </Button>
          )}
        </div>
      )}
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-28">Field</TableHead>
            <TableHead>Value</TableHead>
            <TableHead className="hidden sm:table-cell">Source</TableHead>
            {sources.map((name) => (
              <TableHead key={name} className="hidden sm:table-cell">
                {name.charAt(0).toUpperCase() + name.slice(1)}
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>{rows.map((row) => (row.kind === 'field' ? renderLeaf(row) : renderHeading(row)))}</TableBody>
      </Table>
    </div>
  );
}

/** A document read a person checks: the file, the floor, and one table per record; values are inputs while the review is open and the step takes a correction. */
export function DocumentReadSection({
  read,
  open,
  edits,
  onEdit,
  confirmed,
  onConfirm,
  onOpenSource,
}: {
  read: DocumentRead;
  open: boolean;
  edits: ReadEdits;
  onEdit: (record: number, key: string, text: string) => void;
  /** Key-field confirmations; without `onConfirm` (a decided review, or no one to decide) no Confirm is offered. */
  confirmed?: ReadConfirmed;
  onConfirm?: (record: number, key: string) => void;
  /** Shows where a field was read on the document beside the table; without it the source is text. */
  onOpenSource?: (record: number, key: string) => void;
}) {
  const editing = open && read.editable;
  const record = (i: number) => (
    <RecordTable
      key={i}
      tabbed={read.records.length > 1}
      read={read}
      index={i}
      editing={editing}
      edits={edits[i] ?? {}}
      onEdit={(key, text) => onEdit(i, key, text)}
      confirmed={confirmed?.[i]}
      onConfirm={open && onConfirm ? (key) => onConfirm(i, key) : undefined}
      onOpenSource={onOpenSource ? (key) => onOpenSource(i, key) : undefined}
    />
  );
  // Values and cells that need a person; a group or list heading is not counted, its fields and cells are.
  const doubtful = read.records.reduce((n, _, i) => n + fieldsToCheck(read, i), 0);
  return (
    <div className="flex flex-col gap-3" data-testid="document-read">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <Link href={`/data/files?file=${encodeURIComponent(read.fileId)}`} className="flex items-center gap-1.5 font-medium underline-offset-2 hover:underline" data-testid="read-file-link">
          <FileText className="size-4 text-muted-foreground" /> {read.fileName ?? read.fileId}
        </Link>
        <span className="text-xs text-muted-foreground">
          {read.records.length === 1 ? '1 record' : `${read.records.length} records`}
          {doubtful ? ` · ${doubtful === 1 ? '1 field' : `${doubtful} fields`} to check` : ''}
        </span>
      </div>
      {read.reason && (
        // Drawn here, once, so the review and the file's Fields tab both say why nothing was read.
        <Alert data-testid="read-reason">
          <AlertDescription className="block">{read.reason.message}</AlertDescription>
        </Alert>
      )}
      {read.floor != null && <p className="text-xs text-muted-foreground">Fields under {pct(read.floor)} need a check{editing ? '. Correct a value before approving; the case opens on what you approve.' : '.'}</p>}
      {read.records.length > 1 ? (
        // One record at a time: a tab per person the document names, each with its own key fields.
        <Tabs defaultValue="0" className="gap-3" data-testid="read-record-tabs">
          <TabsList className="h-auto w-full flex-wrap justify-start">
            {read.records.map((rec, i) => (
              <TabsTrigger key={i} value={String(i)} className="flex-none" data-testid={`read-record-tab-${i}`}>
                {shown(rec.values.name) || `Record ${i + 1}`}
              </TabsTrigger>
            ))}
          </TabsList>
          {read.records.map((_, i) => (
            <TabsContent key={i} value={String(i)}>
              {record(i)}
            </TabsContent>
          ))}
        </Tabs>
      ) : (
        record(0)
      )}
    </div>
  );
}

/** The reply a review approves, as it will be sent, and the case each of the document's runs opened. */
export function ReplySection({ reply }: { reply: ReplyPreview }) {
  return (
    <div className="flex flex-col gap-3" data-testid="reply-preview">
      <EmailPreview testId="reply" from={reply.mailbox ?? 'The workspace sender'} to={reply.to} subject={reply.subject} body={reply.body} />
      {reply.cases.length > 0 && (
        <Rows className="rounded-lg border">
          {reply.cases.map((c, i) => (
            <Row
              key={c.runId}
              title={<span className="font-normal">Debtor {i + 1}</span>}
              description={<span className="font-mono text-xs">{c.runId}</span>}
              trailing={
                c.caseId ? (
                  <Link href={`/work/cases/${encodeURIComponent(c.caseId)}`} className="text-xs underline underline-offset-2" data-testid={`reply-case-${c.runId}`}>
                    {c.caseId}
                  </Link>
                ) : (
                  <span className="text-xs text-muted-foreground" data-testid={`reply-case-${c.runId}`}>
                    Opening
                  </span>
                )
              }
            />
          ))}
        </Rows>
      )}
    </div>
  );
}
