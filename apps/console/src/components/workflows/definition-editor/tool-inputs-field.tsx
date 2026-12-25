'use client';

import * as React from 'react';
import { X } from 'lucide-react';

import { FormField, FormFieldGroup } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { missingRequired, RunInputFields } from '@/components/workflows/run-input-form';
import { useToolRow } from '@/hooks/queries';

import { FieldSourceContext } from './field-picker';
import { MappingInput, MappingsInput } from './node-form';
import { toolInputs, typeErrors, withHints, withInput } from './tool-inputs';

/**
 * A tool step's Input: each input of the picked action under its own name, then saved names the action does not have.
 * Where the inputs cannot be listed, the rows named by hand stay, with a line saying why.
 */
export function ToolInputsField({ id, label, action, value, error, onChange }: { id: string; label: string; action: string | undefined; value: Record<string, unknown>; error?: string; onChange: (next: Record<string, unknown>) => void }) {
  const { readOnly } = React.useContext(FieldSourceContext);
  const tool = useToolRow(action ?? null);
  const view = toolInputs(action, { loading: tool.isLoading, data: tool.data, error: tool.error ?? undefined, errorUpdateCount: tool.errorUpdateCount }, value);
  const retry = () => void tool.refetch();
  let body: React.ReactNode;
  if (view.mode === 'loading')
    body = (
      <div className="flex flex-col gap-4" data-testid={`${id}-loading`} aria-busy>
        {[0, 1].map((i) => (
          <div key={i} className="flex flex-col gap-1.5">
            <Skeleton className="h-4 w-1/3" />
            <Skeleton className="h-9 w-full" />
          </div>
        ))}
      </div>
    );
  else if (view.mode === 'free')
    body = (
      <>
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm text-muted-foreground" data-testid={`${id}-why`}>
            {view.reason}
          </p>
          {view.retry &&
            (readOnly ? (
              // Reading again changes nothing, and a button inside the locked sheet's fieldset cannot be pressed.
              <Button asChild variant="outline" size="sm">
                <span role="button" tabIndex={0} onClick={retry} onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), retry())}>
                  Try again
                </span>
              </Button>
            ) : (
              <Button type="button" variant="outline" size="sm" onClick={retry} disabled={tool.isFetching}>
                Try again
              </Button>
            ))}
        </div>
        <MappingsInput id={id} value={value} onChange={onChange} canAdd={!view.noAdd} />
      </>
    );
  else {
    // A row under its real name is asked for by that name, as written.
    const asNamed = Object.fromEntries(view.rows.filter((row) => row.label === row.name).map((row) => [row.name, row.name]));
    // The gateway takes `[]` for a required list, so a step does not ask for one; the run forms still do.
    const missing = Object.fromEntries(Object.entries(missingRequired(view.schema, value, asNamed)).filter(([name]) => !Array.isArray(value[name])));
    const errors = withHints(view.schema, { ...missing, ...typeErrors(view.schema, value) });
    body = (
      <div className="flex min-w-0 flex-col gap-4 break-words" data-testid={`${id}-rows`}>
        {/* Keyed by action, so a half-typed value never carries over to another action's input of the same name. */}
        <RunInputFields key={action} mapped schema={view.schema} value={value} onChange={onChange} idPrefix={id} errors={errors} />
        {view.rows
          .filter((row) => row.note)
          .map((row) => (
            <FormField
              key={row.name}
              id={`${id}-${row.name}`}
              label={row.name}
              hint={row.note}
              action={
                !readOnly && (
                  <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${row.name}`} onClick={() => onChange(withInput(value, row.name, undefined))}>
                    <X />
                  </Button>
                )
              }
            >
              {/* Emptied, it stays listed until removed, so it can be typed again. */}
              <MappingInput id={`${id}-${row.name}`} value={row.value} onChange={(v) => onChange({ ...value, [row.name]: v ?? '' })} />
            </FormField>
          ))}
      </div>
    );
  }
  return (
    <FormFieldGroup label={label} optional={view.mode !== 'inputs'} error={error}>
      {body}
    </FormFieldGroup>
  );
}
