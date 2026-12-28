'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Pencil, Trash2 } from 'lucide-react';

import { DataTableWithViews } from '@/components/data-table-with-views';
import { fieldLabel } from '@/components/document-types/samples-panel';
import { percentText } from '@/components/document-types/type-draft';
import { FIELD_TYPE_LABELS } from '@/components/document-types/version-fields-editor';
import { StopRowClick } from '@/components/shared/form-field';
import { ListCell, TextCell } from '@/components/shared/table-cells';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import type { DocumentField } from '@/lib/types/document-types';

type Row = DocumentField & { onRowClick?: () => void; rowTestId: string };

/** What a field's type allows: the values of a list to choose from, or the fields inside a list or a group. */
const allowed = (f: DocumentField): string[] => (f.type === 'enum' ? (f.options ?? []) : (f.fields ?? []).map(fieldLabel));

const review = (f: DocumentField) => (f.alwaysReview ? 'Always reviewed' : f.reviewBelow != null ? `Reviewed below ${percentText(f.reviewBelow)}%` : undefined);

/** A version's fields and the note each gives the reader. With `onOpen` a row opens its field to be changed. */
export function FieldsTable({ fields, changed, onOpen, onRemove, testId = 'fields-table' }: { fields: DocumentField[]; changed?: (key: string) => boolean; onOpen?: (index: number) => void; onRemove?: (index: number) => void; testId?: string }) {
  const columns: ColumnDef<Row>[] = [
    {
      id: 'field',
      header: 'Field',
      meta: { kind: 'name' },
      cell: ({ row }) => (
        <>
          <div className="flex items-center gap-2 font-medium">
            <span>{fieldLabel(row.original)}</span>
            {changed?.(row.original.key) && <Badge variant="secondary">Changed</Badge>}
          </div>
          <div className="font-mono text-xs font-normal text-muted-foreground">{row.original.key}</div>
        </>
      ),
    },
    {
      id: 'type',
      header: 'Type',
      cell: ({ row }) => {
        const values = allowed(row.original);
        return (
          <>
            {FIELD_TYPE_LABELS[row.original.type]}
            {values.length > 0 && <ListCell values={values} label={row.original.type === 'enum' ? 'Allowed values' : 'Fields inside'} className="max-w-56 text-xs text-muted-foreground" />}
          </>
        );
      },
    },
    {
      id: 'required',
      header: 'Required',
      cell: ({ row }) => {
        const limit = review(row.original);
        return (
          <>
            {row.original.required ? 'Required' : <span className="text-muted-foreground">Optional</span>}
            {limit && <div className="text-xs text-muted-foreground">{limit}</div>}
          </>
        );
      },
    },
    {
      id: 'note',
      header: 'Note for the reader',
      cell: ({ row }) => (row.original.description ? <TextCell className="max-w-md text-muted-foreground">{row.original.description}</TextCell> : <span className="text-muted-foreground">None</span>),
    },
  ];
  if (onOpen)
    columns.push({
      id: 'actions',
      meta: { kind: 'actions' },
      cell: ({ row }) => (
        <StopRowClick>
          <Button type="button" variant="ghost" size="icon" className="max-sm:hidden" aria-label={`Edit ${fieldLabel(row.original)}`} onClick={() => onOpen(row.index)}>
            <Pencil className="size-4" />
          </Button>
          <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${fieldLabel(row.original)}`} disabled={fields.length === 1} onClick={() => onRemove?.(row.index)}>
            <Trash2 className="size-4" />
          </Button>
        </StopRowClick>
      ),
    });
  return (
    <div data-testid={testId}>
      <DataTableWithViews
        columns={columns}
        data={fields.map((f, i): Row => ({ ...f, rowTestId: `field-row-${f.key}`, onRowClick: onOpen && (() => onOpen(i)) }))}
        getRowId={(f) => f.key}
        hideToolbar
        allRows
        rowNoun="fields"
      />
    </div>
  );
}
