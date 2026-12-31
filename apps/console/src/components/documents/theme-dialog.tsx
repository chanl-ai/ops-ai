'use client';

import * as React from 'react';
import { Plus, X } from 'lucide-react';

import { DialogShell } from '@/components/shared/dialog-shell';
import { ChoiceField as Choice, ColourField as Colour } from '@/components/documents/theme-fields';
import { Button } from '@/components/ui/button';
import type { ThemeChange, WrittenRecord } from '@/lib/types/written';
import type { Look } from '@/lib/written/theme';
import { CHART_MOST, changeOf, FONTS, formOf, hardToRead, hexOf, SIZES, themeNotSaved, undoOf, type ThemeForm } from '@/lib/written/theme-form';

export interface ThemeDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCloseAutoFocus?: (event: Event) => void;
  /** The look the document holds now; `null` where it has none. */
  theme: Look | null | undefined;
  revision: number;
  /** Stores the change and answers what the document then holds. */
  onSave: (input: { theme: ThemeChange | null; seen: number }) => Promise<Pick<WrittenRecord, 'theme'>>;
  /** `saved` is what the document holds now, `back` what takes the change back. */
  onSaved: (saved: Look | null, back: ThemeChange | null) => void;
}

/** The document's fonts, size and colours. Only what is changed here is sent. */
export function ThemeDialog({ open, onOpenChange, onCloseAutoFocus, theme,revision, onSave, onSaved }: ThemeDialogProps) {
  // What the dialog opened on: the change is measured against it, whatever arrives meanwhile.
  const [from, setFrom] = React.useState<{ look: Look | null; seen: number }>({ look: null, seen: 0 });
  const [form, setForm] = React.useState<ThemeForm>(() => formOf(null));
  const [error, setError] = React.useState<string>();
  const [saving, setSaving] = React.useState(false);
  React.useEffect(() => {
    if (!open) return;
    setFrom({ look: theme ?? null, seen: revision });
    setForm(formOf(theme));
    setError(undefined);
    // Filled when opened, and left alone while the person works in it.
  }, [open]);

  const set = (part: Partial<ThemeForm>) => {
    setForm((held) => ({ ...held, ...part }));
    setError(undefined);
  };
  const series = (i: number, value: string) => set({ chart: form.chart.map((c, n) => (n === i ? value : c)) });
  const colours = [form.brand, form.accent, form.text, ...form.chart];
  const whole = colours.every((c) => hexOf(c));

  const send = async (change: ThemeChange | null) => {
    setSaving(true);
    try {
      const now = await onSave({ theme: change, seen: from.seen });
      onOpenChange(false);
      onSaved(now.theme ?? null, undoOf(from.look, change));
    } catch (failed) {
      const why = themeNotSaved(failed);
      setError(why.why);
      // Saving again keeps the person's choice over the newer one.
      if (why.seen !== undefined) setFrom((held) => ({ ...held, seen: why.seen! }));
    } finally {
      setSaving(false);
    }
  };

  const save = () => {
    if (!whole) return;
    const hexed = { ...form, brand: hexOf(form.brand)!, accent: hexOf(form.accent)!, text: hexOf(form.text)!, chart: form.chart.map((c) => hexOf(c)!) };
    const change = changeOf(formOf(from.look), hexed);
    if (!change) return onOpenChange(false);
    void send(change);
  };

  const warning = (value: string) => {
    const hex = hexOf(value);
    return hex && hardToRead(hex) ? <p className="mt-1 text-xs text-warning-text" role="status">Text in this colour is hard to read.</p> : null;
  };

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      onCloseAutoFocus={onCloseAutoFocus}
      size="md"
      title="Theme"
      onSubmit={save}
      footer={
        <div className="flex w-full flex-wrap items-center gap-2">
          <Button type="button" variant="ghost" disabled={saving || !from.look} onClick={() => void send(null)} data-testid="theme-default">
            Use default
          </Button>
          <Button type="button" variant="outline" className="ml-auto" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" disabled={saving || !whole} data-testid="theme-save">
            Save
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-3">
          <Choice id="theme-heading-font" label="Heading font" value={form.headingFont} options={FONTS} onChange={(headingFont) => set({ headingFont })} />
          <Choice id="theme-text-font" label="Text font" value={form.textFont} options={FONTS} onChange={(textFont) => set({ textFont })} />
          <Choice id="theme-size" label="Text size" value={String(form.textSize)} options={[...new Set([...SIZES, form.textSize])].sort((a, b) => a - b).map(String)} onChange={(size) => set({ textSize: Number(size) })} />
          <div>
            <Colour id="theme-brand" label="Brand colour" value={form.brand} onChange={(brand) => set({ brand })} />
            {warning(form.brand)}
          </div>
          <div>
            <Colour id="theme-text" label="Text colour" value={form.text} onChange={(text) => set({ text })} />
            {warning(form.text)}
          </div>
          <Colour id="theme-accent" label="Accent colour" value={form.accent} onChange={(accent) => set({ accent })} />
          {form.chart.map((colour, i) => (
            <Colour key={i} id={`theme-chart-${i}`} label={`Chart colour ${i + 1}`} value={colour} onChange={(value) => series(i, value)}>
              {form.chart.length > 1 && (
                <Button type="button" variant="ghost" size="icon" aria-label={`Remove chart colour ${i + 1}`} onClick={() => set({ chart: form.chart.filter((_, n) => n !== i) })} data-testid={`theme-chart-remove-${i}`}>
                  <X aria-hidden />
                </Button>
              )}
            </Colour>
          ))}
        {form.chart.length < CHART_MOST && (
          <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => set({ chart: [...form.chart, form.brand] })} data-testid="theme-chart-add">
            <Plus aria-hidden /> Add colour
          </Button>
        )}
        {error && <p className="text-sm text-destructive" role="alert" data-testid="theme-error">{error}</p>}
      </div>
    </DialogShell>
  );
}
