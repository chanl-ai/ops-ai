"use client";

import * as React from "react";
import { Plus, Trash2 } from "lucide-react";

import { DATE_ORDER_LABEL, type DateOrder } from "@/components/document-types/type-draft";
import { FormField } from "@/components/shared/form-field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type {
  DocumentField,
  DocumentFieldType,
  DocumentTypeVersionInput,
} from "@/lib/types/document-types";

export const FIELD_TYPE_LABELS: Record<DocumentFieldType, string> = {
  text: "Text",
  number: "Number",
  money: "Money",
  rate: "Rate",
  date: "Date",
  boolean: "True or false",
  enum: "One of a list",
  group: "Group",
  list: "List",
};
/** A group or a list holds fields of its own. */
export const nested = (t: DocumentFieldType) => t === "group" || t === "list";
export const PLAIN_TYPES = (Object.keys(FIELD_TYPE_LABELS) as DocumentFieldType[]).filter(
  (t) => !nested(t),
);
const KEY = /^[a-z0-9_]+$/;

/** One field as typed: options and the review threshold stay text until saved, so half-typed values are kept. */
export interface FieldDraft {
  key: string;
  label: string;
  type: DocumentFieldType;
  required: boolean;
  options: string;
  reviewBelow: string;
}

/** The fields, the several-records switch and the type-wide review threshold of one version, as typed. */
export interface VersionDraft {
  fields: FieldDraft[];
  many: boolean;
  reviewBelow: string;
  /** Asked once a field is a date. */
  dateOrder?: DateOrder;
}

export interface VersionDraftErrors {
  fields?: string;
  rows?: Record<number, string>;
  dateOrder?: string;
  reviewBelow?: string;
}

const blankField = (): FieldDraft => ({
  key: "",
  label: "",
  type: "text",
  required: false,
  options: "",
  reviewBelow: "",
});

export const emptyVersionDraft = (): VersionDraft => ({
  fields: [blankField()],
  many: false,
  reviewBelow: "",
});

const confidence = (text: string) => {
  const t = text.trim();
  if (!t) return { value: undefined, ok: true };
  const n = Number(t);
  return { value: n, ok: !Number.isNaN(n) && n >= 0 && n <= 1 };
};
const optionsOf = (text: string) =>
  text
    .split(",")
    .map((o) => o.trim())
    .filter(Boolean);

const hasDate = (d: VersionDraft) => d.fields.some((f) => f.type === "date");

export function versionErrors(d: VersionDraft): VersionDraftErrors {
  const rows: Record<number, string> = {};
  const seen = new Set<string>();
  d.fields.forEach((f, i) => {
    const key = f.key.trim();
    if (!key) rows[i] = "Give the field a key.";
    else if (!KEY.test(key))
      rows[i] = "Keys use lowercase letters, digits and underscores.";
    else if (seen.has(key)) rows[i] = `${key} is used twice.`;
    else if (f.type === "enum" && !optionsOf(f.options).length)
      rows[i] = "List the allowed values.";
    else if (!confidence(f.reviewBelow).ok)
      rows[i] = "Review below is between 0 and 1.";
    seen.add(key);
  });
  return {
    fields: d.fields.length ? undefined : "Add at least one field.",
    rows: Object.keys(rows).length ? rows : undefined,
    dateOrder:
      hasDate(d) && !d.dateOrder
        ? "Choose how 03/04/2026 reads on these documents."
        : undefined,
    reviewBelow: confidence(d.reviewBelow).ok
      ? undefined
      : "Enter a confidence between 0 and 1.",
  };
}

export const hasVersionErrors = (e: VersionDraftErrors) =>
  !!(e.fields || e.rows || e.reviewBelow || e.dateOrder);

export function versionInput(d: VersionDraft): DocumentTypeVersionInput {
  const fields: DocumentField[] = d.fields.map((f) => ({
    key: f.key.trim(),
    type: f.type,
    label: f.label.trim() || undefined,
    required: f.required || undefined,
    options: f.type === "enum" ? optionsOf(f.options) : undefined,
    reviewBelow: confidence(f.reviewBelow).value,
  }));
  return {
    fields,
    many: d.many,
    ...(hasDate(d) ? { dateOrder: d.dateOrder } : {}),
    reviewBelow: confidence(d.reviewBelow).value ?? null,
  };
}

/** Rows of fields edited in place, the "Several records" switch and the review threshold for the whole document. */
export function VersionFieldsEditor({
  value,
  onChange,
  errors,
}: {
  value: VersionDraft;
  onChange: (d: VersionDraft) => void;
  errors?: VersionDraftErrors;
}) {
  const set = (i: number, p: Partial<FieldDraft>) =>
    onChange({
      ...value,
      fields: value.fields.map((f, n) => (n === i ? { ...f, ...p } : f)),
    });
  return (
    <div className="flex flex-col gap-4" data-testid="field-editor">
      <div className="flex flex-col gap-2">
        <Label>Fields</Label>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Key</TableHead>
              <TableHead>Label</TableHead>
              <TableHead>Type</TableHead>
              <TableHead>Required</TableHead>
              <TableHead>Allowed values</TableHead>
              <TableHead>Review below</TableHead>
              <TableHead className="w-10" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {value.fields.map((f, i) => {
              const error = errors?.rows?.[i];
              return (
                <TableRow key={i} data-testid={`field-row-${i}`}>
                  <TableCell className="min-w-36 align-top">
                    <Input
                      aria-label={`Field ${i + 1} key`}
                      data-testid={`field-row-${i}-key`}
                      value={f.key}
                      onChange={(e) => set(i, { key: e.target.value })}
                      placeholder="e.g. case_no"
                      className="font-mono text-xs"
                      aria-invalid={!!error}
                    />
                    {error && (
                      <p className="mt-1 text-xs text-destructive-text">{error}</p>
                    )}
                  </TableCell>
                  <TableCell className="min-w-36 align-top">
                    <Input
                      aria-label={`Field ${i + 1} label`}
                      data-testid={`field-row-${i}-label`}
                      value={f.label}
                      onChange={(e) => set(i, { label: e.target.value })}
                      placeholder="e.g. Case number"
                      className="text-xs"
                    />
                  </TableCell>
                  <TableCell className="min-w-32 align-top">
                    <Select
                      value={f.type}
                      onValueChange={(v) =>
                        set(i, { type: v as DocumentFieldType })
                      }
                    >
                      <SelectTrigger
                        aria-label={`Field ${i + 1} type`}
                        data-testid={`field-row-${i}-type`}
                        className="w-full text-xs"
                      >
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {PLAIN_TYPES.map((t) => (
                          <SelectItem key={t} value={t}>
                            {FIELD_TYPE_LABELS[t]}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </TableCell>
                  <TableCell className="align-top">
                    <Checkbox
                      aria-label={`Field ${i + 1} required`}
                      checked={f.required}
                      onCheckedChange={(v) => set(i, { required: v === true })}
                      className="mt-2"
                    />
                  </TableCell>
                  <TableCell className="min-w-36 align-top">
                    <Input
                      aria-label={`Field ${i + 1} allowed values`}
                      data-testid={`field-row-${i}-options`}
                      value={f.options}
                      onChange={(e) => set(i, { options: e.target.value })}
                      disabled={f.type !== "enum"}
                      placeholder={
                        f.type === "enum" ? "e.g. CAD, USD" : "Lists only"
                      }
                      className="text-xs"
                    />
                  </TableCell>
                  <TableCell className="min-w-24 align-top">
                    <Input
                      aria-label={`Field ${i + 1} review below`}
                      data-testid={`field-row-${i}-review`}
                      value={f.reviewBelow}
                      onChange={(e) => set(i, { reviewBelow: e.target.value })}
                      inputMode="decimal"
                      placeholder="e.g. 0.9"
                      className="text-xs"
                    />
                  </TableCell>
                  <TableCell className="align-top">
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={`Remove ${f.key || `field ${i + 1}`}`}
                      disabled={value.fields.length === 1}
                      onClick={() =>
                        onChange({
                          ...value,
                          fields: value.fields.filter((_, n) => n !== i),
                        })
                      }
                    >
                      <Trash2 className="size-4" />
                    </Button>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
        <div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() =>
              onChange({ ...value, fields: [...value.fields, blankField()] })
            }
            data-testid="add-field"
          >
            <Plus className="size-4" /> Add field
          </Button>
        </div>
        {errors?.fields ? (
          <p className="text-xs text-destructive-text">{errors.fields}</p>
        ) : (
          <p className="text-xs text-muted-foreground">
            A read below a field’s confidence goes to a person in Reviews. Leave
            it empty to use the document’s threshold.
          </p>
        )}
      </div>
      <div className="grid gap-4">
        {hasDate(value) && (
          <FormField id="field-editor-dates" label="Dates" error={errors?.dateOrder}>
            <Select
              value={value.dateOrder ?? ""}
              onValueChange={(v) => onChange({ ...value, dateOrder: v as DateOrder })}
            >
              <SelectTrigger
                id="field-editor-dates"
                data-testid="field-editor-dates"
                className="w-full"
                aria-invalid={!!errors?.dateOrder}
              >
                <SelectValue placeholder="Choose one" />
              </SelectTrigger>
              <SelectContent>
                {(Object.keys(DATE_ORDER_LABEL) as DateOrder[]).map((o) => (
                  <SelectItem key={o} value={o}>
                    {DATE_ORDER_LABEL[o]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </FormField>
        )}
        <div className="flex items-start justify-between gap-3 rounded-lg border px-4 py-3">
          <div className="flex flex-col gap-0.5">
            <Label htmlFor="field-editor-many">Several records</Label>
            <p className="text-xs text-muted-foreground">
              One document can name several people or accounts, each read as its
              own record.
            </p>
          </div>
          <Switch
            id="field-editor-many"
            checked={value.many}
            onCheckedChange={(many) => onChange({ ...value, many })}
            data-testid="field-editor-many"
          />
        </div>
        <FormField
          id="field-editor-review-below"
          data-testid="field-editor-review-below"
          label="Review below"
          optional
          error={errors?.reviewBelow}
          hint="A confidence between 0 and 1 for every field without its own."
        >
          <Input
            id="field-editor-review-below"
            data-testid="field-editor-review-below"
            value={value.reviewBelow}
            onChange={(e) =>
              onChange({ ...value, reviewBelow: e.target.value })
            }
            inputMode="decimal"
            placeholder="e.g. 0.8"
            aria-invalid={!!errors?.reviewBelow}
          />
        </FormField>
      </div>
    </div>
  );
}
