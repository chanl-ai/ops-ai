'use client';

import * as React from 'react';
import { Plus, Search, X } from 'lucide-react';

import { PRESET_ICONS } from '@/components/shared/preset-icons';
import { RichTextEditor, type RichTextEditorHandle } from '@/components/shared/rich-text-editor';
import type { Block, DocumentValue, FieldBlock, InvalidField, ListBlock } from '@/components/shared/instruction-document';
import { Button } from '@/components/ui/button';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { listToText, mergeMissing, textToList } from '@/lib/brief-bands';
import { cn } from '@/lib/utils';
import type { PublishBlocker, Ref, ReferenceContext, ReferenceItem } from '@/lib/types/references';

export interface BriefBandsHandle {
  /** Moves the caret into a heading's text, as a publish problem's "Go to it" does. */
  focus(at: { field: string }): void;
}

export interface BriefBandsProps {
  value: DocumentValue;
  onChange: (next: DocumentValue) => void;
  context: ReferenceContext;
  /** The current names of what the brief mentions; undefined while loading. */
  labels?: ReferenceItem[];
  labelsError?: { retry: () => void };
  /** Publish problems; a missing mention is given back or replaced under the heading it names. */
  missing?: PublishBlocker[];
  invalid?: InvalidField[];
  readOnly?: boolean;
  /** A mention the agent does not hold was written; the page grants it. */
  onMention?: (item: ReferenceItem) => void;
  /** The "Add it back" of a missing mention. */
  onAddBack?: (ref: Ref) => void;
  onMissingChange?: (refs: Ref[]) => void;
  onRemoveBlock?: (key: string) => void;
  onChip?: (key: string, text: string) => void;
  headerSlot?: React.ReactNode;
  belowSlot?: React.ReactNode;
  footerSlot?: React.ReactNode;
  label: string;
  controls?: React.Ref<BriefBandsHandle>;
}

type Chip = NonNullable<FieldBlock['chips']>[number];
const chipOn = (chips: Chip[], text: string) => chips.find((c) => c.text.trim() === text.trim())?.id ?? '';
const toRef = (id: string): Ref | null => {
  const at = id.indexOf(':');
  return at > 0 ? ({ kind: id.slice(0, at), id: id.slice(at + 1) } as Ref) : null;
};

/**
 * The brief as one card of headings, each heading's text the skill page's text editor (Markdown, `@` for a tool,
 * knowledge or skill, `/` for a block). A text heading is the stored text as written; a list heading (Hand off when,
 * Never) is bullet lines in the editor and a list of strings in the stored brief, so the saved brief keeps its shape.
 * An optional heading with nothing in it is one line with Add until it is opened.
 */
export function BriefBands({ value, onChange, context, labels, labelsError, missing = [], invalid = [], readOnly = false, onMention, onAddBack, onMissingChange, onRemoveBlock, onChip, headerSlot, belowSlot, footerSlot, label, controls }: BriefBandsProps) {
  const editors = React.useRef(new Map<string, RichTextEditorHandle | null>());
  const [asked, setAsked] = React.useState<Record<string, boolean>>({});
  const [reports, setReports] = React.useState<Record<string, Ref[]>>({});
  const reported = React.useRef<string>('');
  React.useEffect(() => {
    const merged = mergeMissing(reports);
    const text = JSON.stringify(merged);
    if (text === reported.current) return;
    reported.current = text;
    onMissingChange?.(merged);
  }, [reports, onMissingChange]);
  const wrappers = React.useRef(new Map<string, HTMLElement | null>());
  const open = (key: string) => {
    setAsked((a) => ({ ...a, [key]: true }));
    requestAnimationFrame(() => wrappers.current.get(key)?.querySelector<HTMLElement>('[contenteditable="true"]')?.focus());
  };
  // Replace on a missing mention: the mention is selected, so the next key or an `@` takes its place.
  const replace = (key: string, ref: Ref) => {
    setAsked((a) => ({ ...a, [key]: true }));
    requestAnimationFrame(() => {
      if (!editors.current.get(key)?.focusMention(ref)) wrappers.current.get(key)?.querySelector<HTMLElement>('[contenteditable="true"]')?.focus();
    });
  };
  React.useImperativeHandle(
    controls,
    () => ({
      focus: ({ field }) => {
        setAsked((a) => ({ ...a, [field]: true }));
        requestAnimationFrame(() => {
          const holder = wrappers.current.get(field);
          holder?.scrollIntoView({ block: 'center', behavior: 'smooth' });
          holder?.querySelector<HTMLElement>('[contenteditable="true"]')?.focus();
        });
      },
    }),
    [],
  );
  const put = (index: number, block: Block) => onChange({ blocks: value.blocks.map((b, i) => (i === index ? block : b)) });
  const bands = value.blocks.flatMap((b, index) => (b.kind === 'steps' ? [] : [{ b, index }]));
  return (
    <div className="rounded-lg border bg-card" data-testid="brief-bands" role="group" aria-label={label}>
      {headerSlot && <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b px-4 py-2">{headerSlot}</div>}
      <div className="flex flex-col gap-4 p-4">
        {bands.map(({ b, index }) => (
          <Band
            key={b.key}
            block={b}
            context={context}
            labels={labels}
            labelsError={labelsError}
            readOnly={readOnly}
            error={invalid.find((i) => i.field === b.key)?.message}
            blockers={missing.filter((m) => m.kind === 'missing_reference' && m.position?.field === b.key)}
            asked={!!asked[b.key]}
            onOpen={() => open(b.key)}
            onReplace={(ref) => replace(b.key, ref)}
            holder={(el) => wrappers.current.set(b.key, el)}
            handle={(h) => editors.current.set(b.key, h)}
            onBlock={(next) => put(index, next)}
            onMention={onMention}
            onAddBack={onAddBack}
            onReport={(refs) => setReports((r) => (JSON.stringify(r[b.key] ?? []) === JSON.stringify(refs) ? r : { ...r, [b.key]: refs }))}
            onRemove={onRemoveBlock && b.kind === 'field' && b.removable ? () => onRemoveBlock(b.key) : undefined}
            onChip={onChip}
          />
        ))}
        {missing.filter((m) => m.kind === 'missing_reference' && !m.position).map((m) => (
          <MissingRow key={m.id} blocker={m} readOnly={readOnly} onAddBack={onAddBack} onChoose={undefined} />
        ))}
      </div>
      {!readOnly && belowSlot && <div className="flex flex-col gap-2 px-4 pb-3">{belowSlot}</div>}
      {footerSlot && <div className="flex flex-wrap items-center gap-2 border-t px-4 py-2">{footerSlot}</div>}
    </div>
  );
}

function MissingRow({ blocker, readOnly, onAddBack, onChoose }: { blocker: PublishBlocker; readOnly: boolean; onAddBack?: (ref: Ref) => void; onChoose?: (ref: Ref) => void }) {
  const ref = blocker.id ? toRef(blocker.id) : null;
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border border-destructive px-3 py-2 text-sm" data-testid="missing-fix">
      <span>{blocker.message}</span>
      {ref && !readOnly && onAddBack && (
        <Button type="button" variant="outline" size="sm" onClick={() => onAddBack(ref)}>
          <Plus /> Restore
        </Button>
      )}
      {ref && !readOnly && onChoose && (
        <Button type="button" variant="outline" size="sm" onClick={() => onChoose(ref)}>
          <Search /> Replace
        </Button>
      )}
    </div>
  );
}

function Band({ block, context, labels, labelsError, readOnly, error, blockers, asked, onOpen, onReplace, holder, handle, onBlock, onMention, onAddBack, onReport, onRemove, onChip }: {
  block: FieldBlock | ListBlock;
  context: ReferenceContext;
  labels?: ReferenceItem[];
  labelsError?: { retry: () => void };
  readOnly: boolean;
  error?: string;
  blockers: PublishBlocker[];
  asked: boolean;
  onOpen: () => void;
  onReplace: (ref: Ref) => void;
  holder: (el: HTMLElement | null) => void;
  handle: (h: RichTextEditorHandle | null) => void;
  onBlock: (next: Block) => void;
  onMention?: (item: ReferenceItem) => void;
  onAddBack?: (ref: Ref) => void;
  onReport: (refs: Ref[]) => void;
  onRemove?: () => void;
  onChip?: (key: string, text: string) => void;
}) {
  const errorId = `${React.useId()}-error`;
  const stored = block.kind === 'field' ? block.text : listToText(block.items);
  // A list's text is kept as typed: the editor may write a bullet differently from the stored items, and reloading it
  // from them on every key would move the caret.
  const [typed, setTyped] = React.useState(stored);
  React.useEffect(() => {
    if (block.kind === 'field') setTyped(block.text);
    else setTyped((t) => (JSON.stringify(textToList(t)) === JSON.stringify(block.items) ? t : listToText(block.items)));
  }, [block]);
  const optional = !!block.optional;
  const empty = (block.kind === 'field' ? block.text : block.items.join('')).trim() === '';
  const collapsed = optional && empty && !asked && !error;
  const chips = block.kind === 'field' ? block.chips : undefined;
  const text = block.kind === 'field' ? block.text : '';
  return (
    <section ref={holder} role="group" aria-label={block.label} aria-invalid={error ? true : undefined} aria-describedby={error ? errorId : undefined} data-field={block.key} data-collapsed={collapsed ? 'yes' : undefined} className="flex flex-col gap-1.5">
      <div className="flex items-center gap-2">
        <div role="heading" aria-level={2} className="text-sm font-semibold">
          {block.label}
          {collapsed && !block.label.includes('·') && <span className="font-normal text-muted-foreground"> · optional</span>}
        </div>
        {block.kind === 'field' && block.note && <span className="text-xs text-muted-foreground">{block.note}</span>}
        {onRemove && !readOnly && (
          <Button type="button" variant="ghost" size="icon" className="ml-auto" aria-label={`Remove ${block.label}`} title={`Remove ${block.label}`} onClick={onRemove} data-testid={`brief-remove-${block.key}`}>
            <X className="size-3.5" />
          </Button>
        )}
        {collapsed && (readOnly ? <span className="text-sm text-muted-foreground">None</span> : (
          <Button type="button" variant="link" size="sm" onClick={onOpen} data-testid={`brief-add-${block.key}`}>
            <Plus /> Add
          </Button>
        ))}
      </div>
      {!readOnly && onChip && chips && chips.length > 0 && (
        <ToggleGroup type="single" variant="outline" size="sm" value={chipOn(chips, text)} onValueChange={() => {}} aria-label={`${block.label} presets`} className="w-full flex-wrap justify-start">
          {chips.map((c) => {
            const Icon = c.icon ? PRESET_ICONS[c.icon] : undefined;
            return (
              <ToggleGroupItem key={c.id} value={c.id} className="min-w-fit flex-none rounded-md border-l" onClick={() => onChip(block.key, c.text)} title={c.text}>
                {Icon && <Icon aria-hidden />}
                {c.label}
              </ToggleGroupItem>
            );
          })}
        </ToggleGroup>
      )}
      <div className={cn('overflow-hidden rounded-md border', collapsed && 'hidden', error && 'ring-2 ring-destructive/40')}>
        <RichTextEditor
          controls={handle}
          value={block.kind === 'field' ? block.text : typed}
          onChange={(t) => {
            if (block.kind === 'field') onBlock({ ...block, text: t });
            else (setTyped(t), onBlock({ ...block, items: textToList(t) }));
          }}
          readOnly={readOnly}
          context={context}
          labels={labels}
          labelsError={labelsError}
          onMissingChange={onReport}
          onMention={(item) => item.held === false && onMention?.(item)}
          placeholder={block.placeholder}
          ariaLabel={block.label}
          bar={false}
          testId="rich-text"
        />
      </div>
      {error && (
        <p id={errorId} className="text-xs text-destructive-text">
          {error}
        </p>
      )}
      {blockers.map((m) => (
        <MissingRow key={`${m.id}/${m.position?.field}`} blocker={m} readOnly={readOnly} onAddBack={onAddBack} onChoose={onReplace} />
      ))}
    </section>
  );
}
