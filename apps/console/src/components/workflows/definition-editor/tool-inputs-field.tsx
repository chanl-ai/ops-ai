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
import { type ToolInputs, toolInputs, typeErrors, withHints, withInput } from './tool-inputs';

/**
 * Holds the rows named by hand while the focus is in them or in a menu they opened, so a read that comes back does not
 * replace the control a person is using. No focus is moved: the rows are swapped once it has left.
 */
function useHeldRows(action: string | undefined, latest: ToolInputs) {
  const [held, setHeld] = React.useState<{ action: string | undefined; view: ToolInputs } | null>(null);
  const focused = React.useRef<Element | null>(null);
  // Asked a turn later: between two controls nothing has the focus yet, and leaving the browser window keeps it.
  const recheck = () => void setTimeout(() => document.activeElement !== focused.current && setHeld(null));
  // A control taken off the page (the box a picked field replaces) sends no blur.
  React.useEffect(() => {
    if (held) recheck();
  });
  const view = held && held.action === action ? held.view : latest;
  return {
    view,
    // React reports focus and blur from a menu these rows opened too, though it is drawn elsewhere on the page.
    rows: {
      onFocus: (e: React.FocusEvent) => {
        focused.current = e.target;
        setHeld({ action, view });
      },
      onBlur: recheck,
    },
  };
}

/**
 * A tool step's Input: each input of the picked action under its own name, then saved names the action does not have.
 * Where the inputs cannot be listed, the rows named by hand stay, with a line saying why.
 */
export function ToolInputsField({ id, label, action, value, error, onChange }: { id: string; label: string; action: string | undefined; value: Record<string, unknown>; error?: string; onChange: (next: Record<string, unknown>) => void }) {
  const { readOnly } = React.useContext(FieldSourceContext);
  const tool = useToolRow(action ?? null);
  const read = { loading: tool.isLoading, data: tool.data, error: tool.error ?? undefined, errorUpdateCount: tool.errorUpdateCount };
  const { view, rows } = useHeldRows(action, toolInputs(action, read, value));
  const group = React.useRef<HTMLDivElement>(null);
  // Asking for the inputs takes the focus out of the rows, so they are listed as soon as they arrive.
  const retry = () => {
    group.current?.focus();
    void tool.refetch();
  };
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
        <div {...rows}>
          <MappingsInput id={id} value={value} onChange={onChange} canAdd={!view.noAdd} />
        </div>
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
      {/* `nokey`: j, k and the arrows typed here do not change step, and React Flow's keys skip it. */}
      <div ref={group} role="group" aria-label={label} tabIndex={-1} className="nokey flex min-w-0 flex-col gap-2 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring">
        {body}
      </div>
    </FormFieldGroup>
  );
}
