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
 * Keeps the keyboard in a tool step's inputs when the control that has it is replaced or disabled: a read that comes
 * back, or another list of inputs, draws new controls for the same names. Focus goes to the same name's value field,
 * with the caret where it was, else to the box around the inputs. Focus the person moved elsewhere stays there.
 * `names` are the rows named by hand, whose fields are numbered; without it a field's id ends in its input's name.
 */
function useKeptFocus(id: string, names: string[] | undefined) {
  const box = React.useRef<HTMLDivElement>(null);
  const held = React.useRef<{ el: HTMLElement; name?: string } | null>(null);
  const nameOf = (el: HTMLElement) => {
    for (let at: HTMLElement | null = el; at && at !== box.current && at.getAttribute('data-testid') !== `${id}-rows`; at = at.parentElement) {
      const key = (at.matches('[data-mapping]') ? at : at.querySelector('[data-mapping]'))?.getAttribute('data-mapping')?.slice(id.length + 1);
      if (key !== undefined) return names ? names[Number(key)] : key;
    }
    return undefined;
  };
  // After every commit: a row can be renamed while its Name box has focus, and any commit can replace the control.
  React.useLayoutEffect(() => {
    const was = held.current;
    if (!was) return;
    if (was.el.isConnected && !(was.el as HTMLButtonElement).disabled) {
      was.name = nameOf(was.el);
      return;
    }
    held.current = null;
    const now = document.activeElement;
    if (now && now !== document.body && now !== was.el) return;
    const key = names && was.name !== undefined ? names.indexOf(was.name) : was.name;
    const field = key === undefined ? null : document.getElementById(`${id}-${key}`);
    if (field && box.current?.contains(field)) field.focus();
    if (!field || document.activeElement !== field) box.current?.focus();
    // An input off the page still knows its caret. The Name box has no id, and its caret means nothing in the value.
    else if (field instanceof HTMLInputElement && was.el instanceof HTMLInputElement && was.el.id) field.setSelectionRange(was.el.selectionStart, was.el.selectionEnd);
  });
  return {
    ref: box,
    onFocus: (e: React.FocusEvent<HTMLElement>) => {
      // React also reports focus in a menu these inputs opened, which is drawn elsewhere on the page.
      if (box.current?.contains(e.target)) held.current = { el: e.target, name: nameOf(e.target) };
    },
    onBlur: (e: React.FocusEvent<HTMLElement>) => {
      // Leaving the browser window blurs the control too, but it stays the page's active one.
      if (document.activeElement !== e.target) held.current = null;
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
  const view = toolInputs(action, { loading: tool.isLoading, data: tool.data, error: tool.error ?? undefined, errorUpdateCount: tool.errorUpdateCount }, value);
  const kept = useKeptFocus(id, view.mode === 'free' ? Object.keys(value) : undefined);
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
      {/* `nokey`: Backspace outside a text box deletes the selected step, unless it is pressed in an element of this class. */}
      <div {...kept} role="group" aria-label={label} tabIndex={-1} className="nokey flex min-w-0 flex-col gap-2 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring">
        {body}
      </div>
    </FormFieldGroup>
  );
}
