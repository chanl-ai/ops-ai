'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';

import { DataTableWithViews } from '@/components/data-table-with-views';
import { fieldLabel } from '@/components/document-types/samples-panel';
import { asText } from '@/components/reviews/document-read';
import { ListCell } from '@/components/shared/table-cells';
import { Badge } from '@/components/ui/badge';
import type { DocumentField, TriedFile } from '@/lib/types/document-types';
import { cn } from '@/lib/utils';

type Tried = TriedFile['records'][number]['fields'][string];
type Row = { field: DocumentField; tried: Tried; rowTestId: string };

const empty = (v: unknown) => v === null || v === undefined || v === '';
const held = (v: unknown, key: string): unknown => (v && typeof v === 'object' ? (v as Record<string, unknown>)[key] : undefined);

/** A value as lines a person reads: a list's rows, a group's fields by name, or the one value. */
function lines(field: DocumentField, v: unknown): string[] {
  if (empty(v)) return [];
  if (Array.isArray(v)) return v.map((row) => (field.fields ?? []).flatMap((f) => lines(f, held(row, f.key))).join(', ') || 'Empty row');
  if (field.type === 'group') return (field.fields ?? []).filter((f) => !empty(held(v, f.key))).map((f) => `${fieldLabel(f)}: ${lines(f, held(v, f.key)).join(', ')}`);
  return [asText(field, v)];
}

function ValueCell({ field, value, className }: { field: DocumentField; value: unknown; className?: string }) {
  return <ListCell values={lines(field, value)} shown={field.type === 'list' ? 1 : 3} empty="Not read" label={fieldLabel(field)} className={cn('max-w-22 sm:max-w-56', className)} />;
}

/** One file's values as the try read them, each beside the value the file holds now; a first read has nothing beside it. */
export function TriedValues({ file, fields }: { file: TriedFile; fields: DocumentField[] }) {
  const first = file.changedValues === null;
  const columns: ColumnDef<Row>[] = [
    {
      id: 'field',
      header: 'Field',
      // Narrower than a name column's own width on a phone, so the old and the new value both show beside it.
      meta: { kind: 'name', wrap: true, className: 'min-w-24 sm:min-w-60' },
      cell: ({ row }) => (
        <div className="flex flex-col items-start gap-1 font-medium sm:flex-row sm:items-center sm:gap-2">
          {fieldLabel(row.original.field)}
          {row.original.tried.changed && <Badge variant="secondary">Changed</Badge>}
        </div>
      ),
    },
    ...(first
      ? []
      : [
          {
            id: 'now',
            header: 'Now',
            cell: ({ row }) => <ValueCell field={row.original.field} value={row.original.tried.stored} className={row.original.tried.changed ? 'text-muted-foreground' : undefined} />,
          } satisfies ColumnDef<Row>,
        ]),
    {
      id: 'tried',
      header: 'With your changes',
      cell: ({ row }) => <ValueCell field={row.original.field} value={row.original.tried.value} className={row.original.tried.changed ? 'font-medium' : undefined} />,
    },
  ];
  if (!file.records.length) return <p className="text-sm text-muted-foreground">No record was found in this file.</p>;
  return (
    <div className="flex flex-col gap-4" data-testid="tried-values">
      {file.records.map((record, i) => (
        <section key={i} className="flex flex-col gap-2" aria-label={file.records.length > 1 ? `Record ${i + 1}` : file.name}>
          {file.records.length > 1 && <h3 className="text-sm font-semibold">Record {i + 1}</h3>}
          <DataTableWithViews
            columns={columns}
            data={fields.flatMap((field): Row[] => (record.fields[field.key] ? [{ field, tried: record.fields[field.key], rowTestId: `tried-${field.key}` }] : []))}
            getRowId={(r) => r.field.key}
            hideToolbar
            allRows
            rowNoun="fields"
          />
        </section>
      ))}
    </div>
  );
}
