import { cn } from '@/lib/utils';

/** A fact's value is tinted on screen only; one without a value is a `mark`, which brings its own yellow. */
export const FIELD_CLASS = '[&_[data-field]]:rounded-sm [&_[data-field]:not([data-missing])]:bg-primary/10 print:[&_[data-field]:not([data-missing])]:bg-transparent [&_[data-field].ProseMirror-selectednode]:ring-2 [&_[data-field].ProseMirror-selectednode]:ring-ring';
export const FACT_TINT = 'rounded-sm bg-primary/10 print:bg-transparent';

/** The lines around a table or a chart (lib/written/block-words.ts); an empty one only in the chosen block. */
export const BLOCK_WORDS_CLASS = cn(
  '[&_[data-table-block]]:my-4 [&_[data-table-block]>.tableWrapper]:my-1 [&_[data-chart-block]]:my-4',
  '[&_:is([data-table-title],[data-chart-title])]:font-semibold [&_:is([data-table-title],[data-chart-title])]:text-(--doc-brand)',
  '[&_:is([data-table-note],[data-chart-unit],[data-chart-note])]:text-xs [&_:is([data-table-note],[data-chart-unit],[data-chart-note])]:text-muted-foreground',
  '[&_:is([data-table-title],[data-table-note],[data-chart-title],[data-chart-unit],[data-chart-note]):has(>br:only-child)]:hidden',
  '[&_:is([data-table-block],[data-chart-block])[data-chosen]>:is([data-table-title],[data-table-note],[data-chart-title],[data-chart-unit],[data-chart-note])]:block',
  // A title says what the chart shows, so the names of its columns are not repeated above it.
  '[&_[data-chart-block]:has(>[data-chart-title]):not(:has(>[data-chart-title]>br:only-child))_[data-series-caption]]:hidden',
);

/**
 * How figures, facts and a signature block are drawn, in the document's own colours and fonts (lib/written/theme.ts).
 * Each stands on the document's paper, so its words read the same when the console is dark.
 */
export const PART_CLASS = cn(
  // No ground of their own and the ring on their box: on sheets the part itself starts where it would have stood and
  // reaches over the gap to where its box was moved (lib/written/pages.ts).
  '[&_:is([data-figures],[data-facts],[data-signature])]:my-4 [&_:is([data-figures],[data-signature])>[data-sheet-box]]:rounded-md [&_:is([data-figures],[data-facts],[data-signature])]:font-(family-name:--doc-text-font) [&_:is([data-figures],[data-facts],[data-signature])]:text-sm [&_:is([data-figures],[data-facts],[data-signature])]:text-(--doc-text) [&_:is([data-figures],[data-signature]).ProseMirror-selectednode>[data-sheet-box]]:ring-2 [&_[data-facts].ProseMirror-selectednode]:ring-2 [&_:is([data-figures],[data-facts],[data-signature])_[data-sheet-box]]:ring-ring [&_[data-facts].ProseMirror-selectednode]:ring-ring',
  // An empty field says what it is for, only where the person is (lib/written/block-words.ts). Taken out of the line
  // without a float, which on any page but the last would drop to its foot (app/sheet.css).
  '[&_[data-chosen]_[data-hint]:has(>br:only-child)]:before:pointer-events-none [&_[data-chosen]_[data-hint]:has(>br:only-child)]:before:absolute [&_[data-chosen]_[data-hint]:has(>br:only-child)]:before:opacity-50 [&_[data-chosen]_[data-hint]:has(>br:only-child)]:before:content-[attr(data-hint)]',
  '[&_[data-figures]>[data-sheet-box]]:grid [&_[data-figures]>[data-sheet-box]]:grid-cols-[repeat(auto-fit,minmax(8rem,1fr))] [&_[data-figures]>[data-sheet-box]]:gap-3 [&[data-paged]_[data-figures]>[data-sheet-box]]:inline-grid',
  '[&_[data-tile]]:min-w-0 [&_[data-tile]]:border-t-4 [&_[data-tile]]:border-(--doc-accent) [&_[data-tile]]:bg-(--doc-tint) [&_[data-tile]]:px-3 [&_[data-tile]]:py-2',
  '[&_[data-figure-label]]:text-xs [&_[data-figure-label]]:text-(--doc-muted) [&_[data-figure-note]]:text-xs',
  // The tile the person is in keeps its note line, so a note can be typed.
  '[&_[data-figures][data-bare]_[data-tile]:not([data-chosen])_[data-figure-note]]:hidden',
  '[&_[data-figure-value]]:font-(family-name:--doc-heading-font) [&_[data-figure-value]]:text-2xl [&_[data-figure-value]]:font-semibold [&_[data-figure-value]]:text-(--doc-brand)',
  '[&_[data-facts]]:border-t [&_[data-facts]]:border-(--doc-brand) [&_[data-fact]]:grid [&_[data-fact]]:grid-cols-[minmax(0,1fr)_minmax(0,3fr)] [&_[data-fact]]:gap-3 [&_[data-fact]]:border-b [&_[data-fact]]:border-(--doc-line) [&_[data-fact]]:py-2 [&[data-paged]_[data-fact]]:inline-grid [&[data-paged]_[data-fact]]:w-full [&[data-paged]_[data-fact]]:align-top [&_[data-fact-name]]:text-(--doc-muted)',
  '[&_[data-signature]>[data-sheet-box]]:grid [&_[data-signature]>[data-sheet-box]]:gap-x-8 [&_[data-signature]>[data-sheet-box]]:gap-y-6 sm:[&_[data-signature]>[data-sheet-box]]:grid-cols-2 [&[data-paged]_[data-signature]>[data-sheet-box]]:inline-grid',
  // Said before the name, as the Word file says it.
  '[&_[data-party-for]:not(:has(>br:only-child)):not(:empty)]:before:content-["For_"]',
  '[&_[data-party]]:min-w-0 [&_[data-party-for]]:font-semibold [&_[data-party-for]]:text-(--doc-brand) [&_[data-party-name]_[data-text]]:font-semibold',
  '[&_[data-lines]]:grid [&_[data-lines]]:grid-cols-[2fr_1fr] [&_[data-lines]]:gap-4 [&_[data-lines]]:pt-12 [&_[data-lines]]:pb-3 [&_[data-lines]]:text-xs [&_[data-lines]]:text-(--doc-muted) [&_[data-lines]]:select-none [&_[data-lines]>span]:border-t [&_[data-lines]>span]:border-(--doc-text) [&_[data-lines]>span]:pt-1',
);
