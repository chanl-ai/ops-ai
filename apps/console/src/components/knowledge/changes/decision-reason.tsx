'use client';

import * as React from 'react';

import { FormField } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';

/** The reason kept beside a decision. Most decisions need none, so the field opens on a press, or when the save refused it.
 *  Sits in a wrapping row in front of the decision's buttons. */
export function DecisionReason({ id, value, onChange, error }: { id: string; value: string; onChange: (reason: string) => void; error?: string }) {
  const [open, setOpen] = React.useState(false);
  if (!open && !value && !error)
    return (
      <Button variant="ghost" size="sm" className="-ml-3 text-muted-foreground" onClick={() => setOpen(true)} data-testid={`${id}-add`}>
        Add reason
      </Button>
    );
  return (
    <div className="w-full">
      <FormField id={id} label="Reason (optional)" error={error}>
        <Textarea id={id} value={value} onChange={(e) => onChange(e.target.value)} rows={2} maxLength={500} placeholder="The new hours are confirmed" autoFocus={open} data-testid={id} />
      </FormField>
    </div>
  );
}
