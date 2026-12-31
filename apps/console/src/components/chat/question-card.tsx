'use client';

import * as React from 'react';
import { Check } from 'lucide-react';

import { AnswerField } from '@/components/shared/answer-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Section } from '@/components/shared/surface';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Item, ItemContent } from '@/components/ui/item';
import { shown } from '@/lib/masked-values';
import type { FormWidget, FormWidgetField, WidgetAction } from '@/lib/types/chat';
import { cn } from '@/lib/utils';

/** The built-in tool an agent asks the person a question with; its card is answered once, by the asker. */
export const ASK_TOOL = 'ask_person';

/** Whether a form is the agent's question, which is answered one question at a time. */
export const isQuestion = (widget: FormWidget) => widget.tool === ASK_TOOL && widget.fields.length > 0;

/** More choices than this are a drop-down, not a row each. */
const MOST_ROWS = 5;

/** An agent often writes the same words as the question and as its label; the card then shows them once. */
const saysTheSame = (a: string | undefined, b: string) => {
  const plain = (s: string) => s.trim().replace(/[\s?.:!]+$/, '').toLowerCase();
  return plain(a ?? '') === plain(b);
};

/** What a question offers to press: its choices as rows, or nothing when it is filled in another way. */
const rowsOf = (f: FormWidgetField) => (f.type === 'boolean' ? ['Yes', 'No'] : f.type === 'select' && (f.options?.length ?? 0) <= MOST_ROWS ? f.options : undefined);

/** A choice, a row across the card with no frame of its own. Long words wrap. */
function Choice({ picked, children, ...props }: { picked: boolean } & React.ComponentProps<'button'>) {
  return (
    <Item asChild size="sm" className={cn('-mx-2 w-[calc(100%+1rem)] flex-nowrap px-2 py-2 text-left hover:bg-accent disabled:pointer-events-none disabled:opacity-50', picked && 'bg-muted')}>
      <button type="button" data-choice="" aria-pressed={picked} {...props}>
        <ItemContent className="min-w-0 [overflow-wrap:anywhere]">{children}</ItemContent>
        {picked && <Check className="size-4 shrink-0" aria-hidden />}
      </button>
    </Item>
  );
}

/**
 * How long presses wait after the question changes. The next question is drawn where the pressed row was, so a double
 * click or a double tap would answer it too.
 */
const SETTLE_MS = 300;

const CONTROL = '[data-choice], textarea, input, button';

/** Set when a card was answered here, so the next question to open takes the focus. */
let handOver = false;

export function QuestionSteps({ widget, onAction, arriving }: { widget: FormWidget; onAction?: (action: WidgetAction) => Promise<unknown>; /** The reply is still being written, and this person answers when it ends. */ arriving?: boolean }) {
  const { fields } = widget;
  const [values, setValues] = React.useState<Record<string, string>>(() => Object.fromEntries(fields.map((f) => [f.key, widget.values?.[f.key] ?? f.value ?? ''])));
  const [at, setAt] = React.useState(0);
  // What the service said about an answer it did not take, shown under the question it names.
  const [problem, setProblem] = React.useState('');
  const answeredLine = React.useRef<HTMLParagraphElement>(null);
  const card = React.useRef<HTMLFormElement>(null);
  const footer = React.useRef<HTMLDivElement>(null);
  const area = React.useRef<HTMLDivElement>(null);
  const sentHere = React.useRef(false);
  const changedAt = React.useRef(-Infinity);
  const turned = React.useRef(false);
  const [busy, setBusy] = React.useState(false);
  // Two presses can land before the button is drawn disabled.
  const sending = React.useRef(false);
  const id = React.useId();
  const usable = widget.state === 'open' && !!onAction && !arriving;

  // The buttons come on when the reply ends, which is also a change under a finger already on its way.
  React.useLayoutEffect(() => {
    if (!arriving) changedAt.current = performance.now();
  }, [arriving]);

  // The wait starts once the next question is on the page, however long it took to draw.
  React.useLayoutEffect(() => {
    if (!turned.current) return;
    turned.current = false;
    changedAt.current = performance.now();
    area.current?.querySelector<HTMLElement>(CONTROL)?.focus();
  });

  React.useEffect(() => {
    // The control that held the focus is gone once the answer is stored: the next open question takes it, else the
    // answered line does, and is read out. Never taken from a control the person moved on to.
    if (widget.state === 'submitted') {
      if (!sentHere.current) return;
      sentHere.current = false;
      const holder = document.activeElement;
      if (holder && !holder.contains(answeredLine.current)) return;
      const next = document.querySelector('[data-question="open"]')?.querySelector<HTMLElement>(CONTROL);
      handOver = !next;
      (next ?? answeredLine.current)?.focus();
      return;
    }
    if (!usable || !handOver) return;
    handOver = false;
    const holder = document.activeElement;
    if (!holder || holder === document.body || holder.getAttribute('data-question') === 'answered') card.current?.querySelector<HTMLElement>(CONTROL)?.focus();
  });

  if (widget.state === 'submitted') {
    return (
      <p ref={answeredLine} role="status" tabIndex={-1} data-question="answered" className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
        {shown(fields[0]!.label)}
        {fields.length > 1 && ` and ${fields.length - 1} more`}
      </p>
    );
  }
  if (!onAction && !arriving) {
    return (
      <div className="space-y-2 text-sm [overflow-wrap:anywhere]">
        <p className="text-xs text-muted-foreground">{widget.description}</p>
        {fields.map((f) => (
          <div key={f.key}>
            <p className="font-medium">{shown(f.label)}</p>
            {f.options?.length ? <p className="text-muted-foreground">{shown(f.options.join(' · '))}</p> : null}
          </div>
        ))}
        <p className="text-xs text-muted-foreground">Not answered yet.</p>
      </div>
    );
  }

  const field = fields[at]!;
  const single = fields.length === 1;
  const last = at === fields.length - 1;
  const value = values[field.key] ?? '';
  const answered = !!value.trim();
  const rows = rowsOf(field);
  // The only question of a card, answered by one press: the press sends it.
  const onePress = single && !!rows;
  const skippable = !field.required && !answered;
  // Greyed while sending, and until the reply that asks has ended.
  const off = busy || !!arriving;
  const testId = `chat-form-${field.key}`;

  const turn = (to: number) => {
    turned.current = true;
    setAt(to);
  };
  // A press that changes or answers a question, once the one on the screen has been there long enough to be read.
  // By the press's own time: a page too busy to answer at once must not count its delay as the person's wait.
  const press = (run: () => void) => (e: React.MouseEvent) => {
    if (e.timeStamp - changedAt.current >= SETTLE_MS) run();
  };
  const set = (next: string) => {
    setProblem('');
    setValues((s) => ({ ...s, [field.key]: next }));
  };
  const send = async (all = values) => {
    if (!onAction || sending.current || fields.some((f) => f.required && !all[f.key]?.trim())) return;
    sending.current = true;
    sentHere.current = true;
    setBusy(true);
    setProblem('');
    try {
      await onAction({ type: 'submit', values: Object.fromEntries(fields.map((f) => [f.key, (all[f.key] ?? '').trim()])) });
    } catch (e) {
      sentHere.current = false;
      const said = (e as Error).message;
      const named = fields.findIndex((f) => said.includes(f.label));
      if (named >= 0) setAt(named);
      setProblem(said);
    } finally {
      sending.current = false;
      setBusy(false);
    }
  };
  const choose = (choice: string) => {
    if (sending.current) return;
    set(choice);
    if (onePress) void send({ ...values, [field.key]: choice });
    else if (!last) turn(at + 1);
  };
  const skip = () => {
    set('');
    if (!last) return turn(at + 1);
    void send({ ...values, [field.key]: '' });
  };
  const forward = () => {
    if (field.required && !answered) return;
    // After the last question Enter goes to Send and stops there.
    if (!last) return turn(at + 1);
    changedAt.current = performance.now();
    footer.current?.querySelector<HTMLElement>('[data-send]')?.focus();
  };
  const arrows = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
    const all = [...e.currentTarget.querySelectorAll<HTMLElement>('[data-choice]')];
    const from = all.indexOf(e.target as HTMLElement);
    if (!step || from < 0) return;
    e.preventDefault();
    all[(from + step + all.length) % all.length]?.focus();
  };
  // Typed answers: Enter moves on (and sends a card's only field); in a text area Enter is a new line.
  const typedKeys = (e: React.KeyboardEvent) => {
    if (e.key !== 'Enter' || e.nativeEvent?.isComposing) return;
    const long = field.type === 'textarea';
    if (long && !e.metaKey && !e.ctrlKey) return;
    e.preventDefault();
    if (e.repeat) return;
    if (last && (long || single)) return void send();
    forward();
  };

  const ticked = value.split('\n');
  const answer =
    field.type === 'multi' ? (
      <div className="flex flex-col">
        {field.options?.map((o, n) => (
          <label key={o} className="flex items-center gap-2 py-2 text-sm [overflow-wrap:anywhere]">
            <Checkbox
              data-choice=""
              data-testid={`${testId}-option-${n}`}
              aria-label={shown(o)}
              checked={ticked.includes(o)}
              disabled={off}
              onCheckedChange={(on) => set(field.options!.filter((x) => (x === o ? on === true : ticked.includes(x))).join('\n'))}
            />
            {shown(o)}
          </label>
        ))}
      </div>
    ) : rows ? (
      <div className={'flex flex-col'}>
        {rows.map((o, n) => (
          <Choice key={`${field.key}:${o}`} data-testid={`${testId}-option-${n}`} picked={value === o} disabled={off} onClick={press(() => choose(o))}>
            {shown(o)}
          </Choice>
        ))}
      </div>
    ) : (
      <AnswerField
        key={field.key}
        type={field.type as 'text' | 'textarea' | 'number' | 'date' | 'select'}
        testId={testId}
        value={value}
        onChange={set}
        options={field.options}
        disabled={off}
        invalid={!!problem}
        grouped
        calendar
        onKeyDown={typedKeys}
        aria-labelledby={id}
      />
    );

  return (
    <Section flush>
      <form
        ref={card}
        data-question={usable ? 'open' : 'waiting'}
        aria-labelledby={id}
        className="space-y-3 p-4"
        onSubmit={(e) => e.preventDefault()}
        onKeyDown={(e) => {
          // A held Enter presses each button that takes the focus.
          if (e.key === 'Enter' && e.repeat) e.preventDefault();
        }}
      >
        {!saysTheSame(widget.description, shown(field.label)) && <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">{widget.description}</p>}
        <div className="flex items-start justify-between gap-3">
          <p id={id} className="min-w-0 text-sm font-semibold [overflow-wrap:anywhere]">
            {shown(field.label)}
          </p>
          {!single && (
            <span id={`${id}-place`} className="shrink-0 text-xs text-muted-foreground" aria-live="polite">
              {`${at + 1} of ${fields.length}`}
            </span>
          )}
        </div>
        <div ref={area} role="group" aria-labelledby={single ? id : `${id} ${id}-place`} data-testid={rows || field.type === 'multi' ? testId : undefined} onKeyDown={arrows}>
          {answer}
        </div>
        {problem && (
          <p role="alert" className="text-xs text-destructive [overflow-wrap:anywhere]">
            {problem}
          </p>
        )}
        {(at > 0 || skippable || !onePress) && (
          <div ref={footer} className="flex flex-wrap items-center gap-2">
            {at > 0 && (
              <Button type="button" variant="ghost" size="sm" className="-ml-2.5" disabled={off} onClick={press(() => turn(at - 1))}>
                Back
              </Button>
            )}
            {/* Quiet and first; Send, the card's one coloured button, stands at the end. */}
            {skippable && (
              <Button type="button" variant="ghost" size="sm" className={cn('text-muted-foreground', !at && '-ml-2.5')} disabled={off} onClick={press(skip)} data-testid="chat-form-skip">
                Not sure
              </Button>
            )}
            {onePress ? null : last ? (
              <LoadingButton type="button" size="sm" className="ml-auto" data-send="" isLoading={busy} loadingText="Sending…" disabled={off || skippable || fields.some((f) => f.required && !values[f.key]?.trim())} onClick={press(() => void send())}>
                {widget.submitLabel}
              </LoadingButton>
            ) : (
              answered && (
                <Button type="button" size="sm" className="ml-auto" disabled={off} onClick={press(forward)}>
                  Next
                </Button>
              )
            )}
          </div>
        )}
      </form>
    </Section>
  );
}
