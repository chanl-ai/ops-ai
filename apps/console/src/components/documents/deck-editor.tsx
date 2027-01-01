'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { useEditorState } from '@tiptap/react';
import { ArrowDown, ArrowUp, Bold, ChevronDown, CircleAlert, Ellipsis, Italic, Palette, Plus, Redo2, Trash2, Undo2, Users } from 'lucide-react';
import { nanoid } from 'nanoid';
import { Toolbar } from 'radix-ui';

import { DisabledReason } from '@/components/shared/disabled-reason';
import { SaveState } from '@/components/shared/save-state';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { DropdownMenuCheckboxItem, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from '@/components/ui/dropdown-menu';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { useDeck } from '@/hooks/deck-queries';
import { useSetTheme } from '@/hooks/written-queries';
import type { Layout, WrittenItem } from '@/lib/types/written';
import { cn } from '@/lib/utils';
import { lineOf, titleOf, withLayout, type DeckSlide } from '@/lib/written/deck';
import { factPieces, type Facts } from '@/lib/written/facts';

import { PART_ACTIONS, standing, TABLE_ADDS, TABLE_DELETES, type Action } from './document-actions';
import { BarMenu, Divide, Tool, useNarrowerThan } from './insert-bar';
import { SlideDrawing, slideLook } from './slide-drawing';
import { SlidePart } from './slide-part';
import { ThemeDialog } from './theme-dialog';
import { useFillIn } from './use-fill-in';
import { useThemeChanged } from './use-theme-changed';

/** Narrower than this the slides stand in a row over the one that is open. */
const BESIDE = 640;
const TEXT = ['text'];

/** An open deck, in the same shape as an open document (document-editor.tsx), for whatever frame stands around it. */
export function useOpenedDeck(item: WrittenItem, layouts: Layout[], { row }: { /** The slides to choose from stand in a row over the open one, whatever the width. */ row?: boolean } = {}) {
  // The slides fill the page once; every later version goes through the saver, which keeps what is not stored.
  const [opened] = React.useState(item);
  const { state, saver, save } = useDeck(opened, item, layouts);
  const { slides, mayEdit } = state;
  const [open, setOpen] = React.useState({ key: slides[0]?.key ?? '', at: 0 });
  // The slide that was open may be gone: the one in its place is shown.
  const found = slides.findIndex((s) => s.key === open.key);
  const at = found >= 0 ? found : Math.max(0, Math.min(open.at, slides.length - 1));
  const slide = slides[at] as DeckSlide | undefined;
  const show = (key: string, of = saver.state().slides) => setOpen({ key, at: Math.max(0, of.findIndex((s) => s.key === key)) });

  const [editor, setEditor] = React.useState<Editor | null>(null);
  const onEditor = React.useCallback((one: Editor, here: boolean) => setEditor((held) => (here ? one : held === one ? null : held)), []);
  const [theming, setTheming] = React.useState(false);
  const themeSet = useSetTheme(opened.id);
  const themeChanged = useThemeChanged(themeSet, opened.id);
  const filling = useFillIn(item, save);
  const [factAt, setFactAt] = React.useState<{ name: string; anchor: HTMLElement; seen: number } | null>(null);
  const onFact = (name: string, anchor: HTMLElement) => setFactAt({ name, anchor, seen: item.revision });

  const change = (key: string, how: (slide: DeckSlide) => DeckSlide, tag?: string) => saver.change(saver.state().slides.map((one) => (one.key === key ? how(one) : one)), tag && `${key}/${tag}`);
  const arrange = (next: DeckSlide[], key: string) => {
    saver.change(next);
    show(key);
  };
  /** Undo and Redo open the slide they change, which may not be the one in view. */
  const step = (which: 'undo' | 'redo') => {
    const before = saver.state().slides;
    saver[which]();
    const after = saver.state().slides;
    const moved = after.find((s) => !before.includes(s));
    if (moved) show(moved.key, after);
  };
  const addSlide = () => {
    const added: DeckSlide = { key: nanoid(), layout: layouts.some((l) => l.id === 'message') ? 'message' : (layouts[0]?.id ?? ''), parts: {}, notes: '' };
    arrange([...slides.slice(0, at + 1), added, ...slides.slice(at + 1)], added.key);
  };
  const move = (by: -1 | 1) => {
    if (!slide) return;
    const next = slides.filter((s) => s !== slide);
    next.splice(at + by, 0, slide);
    arrange(next, slide.key);
  };
  const remove = () => {
    if (!slide) return;
    saver.change(slides.filter((s) => s !== slide));
    setOpen({ key: '', at });
  };

  const unsaved = state.status !== 'saved';
  const failed = state.status === 'failed';
  const refused = state.status === 'stale' && !state.clashes.length;
  const toFill = item.toFill;
  const editable = mayEdit && !slide?.left;

  const sheet = (
    <DeckSlides
      row={row}
      slides={slides}
      at={at}
      slide={slide}
      layouts={layouts}
      item={item}
      facts={filling.facts}
      onOpen={(key) => show(key)}
      onKeyDown={(e) => {
        // The page keeps the steps of every slide, so the browser's own Undo of one box is not used.
        if (!mayEdit || e.altKey || !(e.metaKey || e.ctrlKey) || !(e.target as Element).closest('[data-deck]')) return;
        const key = e.key.toLowerCase();
        if (key !== 'z' && key !== 'y') return;
        e.preventDefault();
        e.stopPropagation();
        step(key === 'y' || e.shiftKey ? 'redo' : 'undo');
      }}
      onAdd={mayEdit ? addSlide : undefined}
    >
      {slide && (
        <>
          <div className="overflow-hidden rounded-lg border shadow-sm">
            <SlideDrawing
              slide={slide}
              layouts={layouts}
              title={item.title}
              number={at + 1}
              theme={item.theme}
              facts={filling.facts}
              editable={editable}
              onPart={(slot, part, added) =>
                change(
                  slide.key,
                  (s) => {
                    const { [slot]: _before, ...others } = s.parts;
                    return { ...s, parts: part ? { ...s.parts, [slot]: part } : others };
                  },
                  part && !added ? slot : undefined,
                )
              }
              onEditor={onEditor}
              onFact={onFact}
            />
          </div>
          {slide.left && (
            <Alert data-testid="slide-too-full">
              <CircleAlert aria-hidden />
              <AlertDescription>This slide holds more than its layout has room for. Choose another layout to change it.</AlertDescription>
            </Alert>
          )}
          {(mayEdit || slide.notes) && (
            <div className="flex flex-col gap-2">
              <h2 className="text-sm font-medium">Speaker notes</h2>
              <div
                className={cn('relative min-h-20 rounded-md border bg-card px-3 py-2 text-sm leading-6 [&_.ProseMirror]:min-h-14 [&_.ProseMirror]:whitespace-pre-wrap [&_.ProseMirror]:outline-none [&_[data-slide-hint]]:text-muted-foreground', mayEdit && 'focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/50')}
              >
                <SlidePart
                  key={slide.key}
                  kinds={TEXT}
                  part={notesPart(slide.notes)}
                  editable={mayEdit}
                  facts={filling.facts}
                  label="What to say with this slide"
                  testId="slide-notes"
                  onChange={(part) => part.kind === 'text' && change(slide.key, (s) => ({ ...s, notes: part.text }), 'notes')}
                  onEditor={onEditor}
                  onFact={onFact}
                />
              </div>
            </div>
          )}
        </>
      )}
    </DeckSlides>
  );

  return {
    version: state.version,
    unsaved,
    uploading: false,
    failed,
    save,
    toFill: mayEdit && toFill?.count ? { count: toFill.count, open: filling.openForm } : undefined,
    canSave: mayEdit && !state.clashes.length && !refused,
    status:
      mayEdit || unsaved ? (
        <SaveState compact status={state.status} detail={state.detail ?? undefined} retryStale={refused} onRetry={() => void save()} />
      ) : (
        <DisabledReason reason={item.can?.edit.reason ?? undefined}>
          <Badge variant="secondary" data-testid="document-view-only">View only</Badge>
        </DisabledReason>
      ),
    bar:
      !mayEdit && !failed && !refused ? null : (
        <>
          {mayEdit && (
            <DeckBar
              editor={editor}
              slide={slide}
              layouts={layouts}
              onAdd={addSlide}
              onLayout={(layout) => slide && change(slide.key, (s) => withLayout(s, layout) ?? s)}
              onMove={{ up: at > 0 ? () => move(-1) : undefined, down: at < slides.length - 1 ? () => move(1) : undefined }}
              onDelete={slides.length > 1 ? remove : undefined}
              onTheme={() => setTheming(true)}
              undo={state.undo ? () => step('undo') : undefined}
              redo={state.redo ? () => step('redo') : undefined}
            />
          )}
          {state.clashes.map((clash) => {
            const n = slides.findIndex((s) => s.key === clash.key) + 1;
            return (
              <div key={clash.key} className="border-b bg-card p-3">
                <Alert data-testid="slide-conflict">
                  <Users className="size-4" aria-hidden />
                  <AlertTitle className="line-clamp-none">Someone else changed slide {n} too</AlertTitle>
                  <AlertDescription className="flex w-full flex-col gap-3">
                    <p>Yours is on the page and is not saved.</p>
                    <div className="flex flex-wrap gap-2">
                      <Button type="button" size="sm" onClick={() => (show(clash.key), saver.choose(clash.key, 'mine'))} data-testid="slide-conflict-mine">
                        Keep mine
                      </Button>
                      <Button type="button" size="sm" variant="outline" onClick={() => (show(clash.key), saver.choose(clash.key, 'theirs'))} data-testid="slide-conflict-theirs">
                        Use theirs
                      </Button>
                    </div>
                  </AlertDescription>
                </Alert>
              </div>
            );
          })}
          {(failed || refused) && (
            <div className="bg-card px-2 py-2">
              <Alert variant="destructive" data-testid="document-save-failed">
                <CircleAlert className="size-4" aria-hidden />
                <AlertDescription>Your last change is only on this page. {state.detail}</AlertDescription>
              </Alert>
            </div>
          )}
          {mayEdit && (
            <>
              <ThemeDialog open={theming} onOpenChange={setTheming} theme={item.theme} revision={item.revision} onSave={themeSet.set} onSaved={themeChanged} />
              {factAt && filling.box({ ...factAt, of: factAt, onClose: () => setFactAt(null) })}
              {filling.form((one) => {
                const key = 'pieceId' in one && one.pieceId ? saver.keyOf(one.pieceId) : undefined;
                if (key) show(key);
              })}
            </>
          )}
        </>
      ),
    sheet,
  };
}

/** The notes as a part, the same object while the words are, so typing is not put back into the box. */
const parts = new Map<string, { kind: 'text'; text: string }>();
function notesPart(text: string) {
  const held = parts.get(text);
  if (held) return held;
  if (parts.size > 50) parts.clear();
  const made = { kind: 'text' as const, text };
  parts.set(text, made);
  return made;
}

/** The slides to choose from, beside the one that is open. */
function DeckSlides({ row, slides, at, slide, layouts, item, facts, onOpen, onKeyDown, onAdd, children }: { row?: boolean; slides: DeckSlide[]; at: number; slide?: DeckSlide; layouts: Layout[]; item: WrittenItem; facts: Facts; onOpen: (key: string) => void; onKeyDown: (e: React.KeyboardEvent) => void; onAdd?: () => void; children: React.ReactNode }) {
  const [tight, measure] = useNarrowerThan(BESIDE);
  const narrow = row || tight;
  const list = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    const box = list.current;
    const tab = box?.querySelector<HTMLElement>('[data-state="active"]');
    if (!box || !tab) return;
    // Only the list moves: `scrollIntoView` would move the page under the person too.
    const [outer, inner] = [box.getBoundingClientRect(), tab.getBoundingClientRect()];
    box.scrollTop += Math.min(0, inner.top - outer.top - 4) + Math.max(0, inner.bottom - outer.bottom + 4);
    box.scrollLeft += Math.min(0, inner.left - outer.left - 4) + Math.max(0, inner.right - outer.right + 4);
  }, [slide?.key, at]);
  if (!slide)
    return (
      <div className="flex min-h-64 flex-col items-center justify-center gap-3 text-sm text-muted-foreground" data-testid="deck-empty">
        No slides yet
        {onAdd && (
          <Button type="button" onClick={onAdd} data-testid="deck-empty-add">
            <Plus aria-hidden /> Add slide
          </Button>
        )}
      </div>
    );
  return (
    <div ref={measure} onKeyDownCapture={onKeyDown} data-deck="" className="min-w-0">
      <Tabs value={slide.key} onValueChange={onOpen} orientation={narrow ? 'horizontal' : 'vertical'} className={cn('gap-4', !narrow && 'flex-row items-start')} data-testid="deck">
        <TabsList
          ref={list}
          aria-label="Slides"
          className={cn('h-auto shrink-0 justify-start gap-2 rounded-none bg-transparent p-1', narrow ? 'w-full overflow-x-auto' : 'sticky top-28 max-h-[calc(100dvh-8rem)] w-36 flex-col overflow-y-auto')}
        >
          {slides.map((one, i) => (
            <SlideTab key={one.key} slide={one} number={i + 1} dark={!!layouts.find((l) => l.id === one.layout)?.dark} theme={item.theme} facts={facts} />
          ))}
        </TabsList>
        <TabsContent value={slide.key} className="w-full min-w-0 p-0">
          <div className="mx-auto flex max-w-4xl flex-col gap-4">{children}</div>
        </TabsContent>
      </Tabs>
    </div>
  );
}

const SlideTab = React.memo(function SlideTab({ slide, number, dark, theme, facts }: { slide: DeckSlide; number: number; dark: boolean; theme: WrittenItem['theme']; facts: Facts }) {
  const said = (text: string) => factPieces(text, facts).map((p) => p.text).join('');
  const title = said(titleOf(slide)) || 'No title';
  return (
    <TabsTrigger value={slide.key} aria-label={`Slide ${number}: ${title}`} className="group h-auto flex-none items-start gap-2 border-0 p-0 whitespace-normal focus-visible:ring-0 focus-visible:outline-none data-[state=active]:bg-transparent data-[state=active]:shadow-none dark:data-[state=active]:bg-transparent" data-testid={`slide-tab-${number}`}>
      <span className="w-4 pt-0.5 text-right text-xs text-muted-foreground tabular-nums">{number}</span>
      <span
        className={cn('light-page flex aspect-video w-27 flex-col gap-0.5 overflow-hidden rounded-sm border p-2 text-left font-(family-name:--doc-text-font) group-focus-visible:outline-2 group-focus-visible:outline-offset-3 group-focus-visible:outline-ring group-data-[state=active]:ring-2 group-data-[state=active]:ring-primary', dark ? 'justify-center bg-(--doc-brand) text-(--doc-onBrand)' : 'bg-(--doc-paper) text-(--doc-muted)')}
        style={slideLook(theme)}
      >
        <span className={cn('line-clamp-2 text-[0.5625rem] leading-tight font-semibold', !dark && 'text-(--doc-brand)')}>{title}</span>
        <span className="truncate text-[0.5rem] leading-tight font-normal">{said(lineOf(slide))}</span>
      </span>
    </TabsTrigger>
  );
});

const NOWHERE = { words: false, bold: false, italic: false, table: false, part: null } as const;

/** What can be done to a deck, to the open slide and to the words the cursor is in. */
function DeckBar({ editor, slide, layouts, onAdd, onLayout, onMove, onDelete, onTheme, undo, redo }: { editor: Editor | null; slide?: DeckSlide; layouts: Layout[]; onAdd: () => void; onLayout: (layout: Layout) => void; onMove: { up?: () => void; down?: () => void }; onDelete?: () => void; onTheme: () => void; undo?: () => void; redo?: () => void }) {
  const on = useEditorState({ editor, selector: ({ editor: e }) => (e && !e.isDestroyed ? standing(e) : null) });
  const { words, bold, italic, table, part } = on ?? NOWHERE;
  const current = layouts.find((l) => l.id === slide?.layout);
  const inPart = part && part !== 'cover' && part !== 'signature' ? PART_ACTIONS[part] : null;
  const rows = (actions: Action[], choose: (run: () => void) => () => void) =>
    editor &&
    on &&
    actions.map((a) => (
      <DropdownMenuItem key={a.key} disabled={a.disabled?.(on)} onSelect={choose(() => a.run(editor, () => {}))} data-testid={`slide-part-${a.key}`}>
        {a.label}
      </DropdownMenuItem>
    ));
  return (
    <Toolbar.Root aria-label="Slide tools" className="@container/bar flex items-center gap-1 bg-card py-0.5" data-testid="deck-bar">
      <Toolbar.Button asChild>
        <Button type="button" variant="outline" size="sm" aria-label="Add slide" onClick={onAdd} data-testid="deck-add-slide">
          <Plus aria-hidden /> <span className="hidden @min-[30rem]/bar:inline">Add slide</span>
        </Button>
      </Toolbar.Button>
      <Divide />
      <BarMenu editor={editor} disabled={!slide} aria-label={`Layout: ${current?.name ?? 'none'}`} data-testid="deck-layout" trigger={<><span className="hidden text-muted-foreground @min-[36rem]/bar:inline">Layout:</span> {current?.name} <ChevronDown aria-hidden /></>}>
        {(choose) => (
          <>
            <DropdownMenuLabel>Layout</DropdownMenuLabel>
            {layouts.map((l) => (
              // One without a place for all the slide holds is not offered, so nothing is dropped.
              <DropdownMenuCheckboxItem key={l.id} checked={l.id === current?.id} disabled={!slide || (l.id !== current?.id && !withLayout(slide, l))} onSelect={choose(() => l.id !== current?.id && onLayout(l))} data-testid={`deck-layout-${l.id}`}>
                {l.name}
              </DropdownMenuCheckboxItem>
            ))}
          </>
        )}
      </BarMenu>
      <Divide />
      <Tool icon={Bold} label="Bold" active={bold} disabled={!words} onClick={() => editor?.chain().focus().toggleBold().run()} data-testid="deck-bold" />
      <Tool icon={Italic} label="Italic" active={italic} disabled={!words} onClick={() => editor?.chain().focus().toggleItalic().run()} data-testid="deck-italic" />
      {(table || inPart) && (
        <BarMenu editor={editor} data-testid="deck-part-menu" trigger={<>{table ? 'Table' : inPart!.name} <ChevronDown aria-hidden /></>}>
          {(choose) => (table ? <>{rows(TABLE_ADDS, choose)}{rows(TABLE_DELETES, choose)}</> : rows(inPart!.actions, choose))}
        </BarMenu>
      )}
      <BarMenu editor={editor} aria-label="More" title="More" data-testid="deck-more" trigger={<Ellipsis aria-hidden />}>
        {(choose) => (
          <>
            <DropdownMenuItem disabled={!onMove.up} onSelect={choose(() => onMove.up?.())} data-testid="deck-move-up">
              <ArrowUp aria-hidden /> Move up
            </DropdownMenuItem>
            <DropdownMenuItem disabled={!onMove.down} onSelect={choose(() => onMove.down?.())} data-testid="deck-move-down">
              <ArrowDown aria-hidden /> Move down
            </DropdownMenuItem>
            <DropdownMenuItem variant="destructive" disabled={!onDelete} onSelect={choose(() => onDelete?.())} data-testid="deck-delete-slide">
              <Trash2 aria-hidden /> Delete slide
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={onTheme} data-testid="deck-theme">
              <Palette aria-hidden /> Theme
            </DropdownMenuItem>
          </>
        )}
      </BarMenu>
      <div className="ml-auto flex shrink-0 items-center gap-1">
        <Tool icon={Undo2} label="Undo" disabled={!undo} onClick={() => undo?.()} data-testid="deck-undo" />
        <Tool icon={Redo2} label="Redo" disabled={!redo} onClick={() => redo?.()} data-testid="deck-redo" />
      </div>
    </Toolbar.Root>
  );
}
