'use client';

import * as React from 'react';
import { Loader2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

import { onePage, openPages, pagesToFree, type DrawnPage, type PageSet, type PageSize } from './document-pages';
import { previewKind } from './document-preview';
import { CsvDocument, NoPreview, TextDocument } from './document-text-view';

/** Where a field's value sits on a page, as fractions of the page from its top left (documents-service). */
export interface ViewerBox {
  key: string;
  page: number;
  x: number;
  y: number;
  w: number;
  h: number;
  /** A field to check draws in the warning colour. */
  check?: boolean;
  /** What a screen reader says for the box, naming what it selects; the key and page when left out. */
  label?: string;
}

type PdfPage = { getViewport(o: { scale: number }): { width: number; height: number }; render(o: { canvasContext: CanvasRenderingContext2D; viewport: unknown }): { promise: Promise<void> } };
type PdfDoc = { numPages: number; getPage(n: number): Promise<PdfPage> };

// Each page is drawn once at twice its natural size and shown as an image, so it stays sharp when the frame resizes.
const SCALE = 2;

// Drawn pages held at once. A screenful ahead and behind is a handful of pages, so this leaves room to scroll back
// without drawing again, and a 300-page read never holds more than this many page images.
const KEEP_DRAWN = 30;

async function paintPage(page: PdfPage): Promise<DrawnPage> {
  const viewport = page.getViewport({ scale: SCALE });
  const canvas = document.createElement('canvas');
  canvas.width = viewport.width;
  canvas.height = viewport.height;
  await page.render({ canvasContext: canvas.getContext('2d')!, viewport }).promise;
  return { src: canvas.toDataURL('image/png'), width: viewport.width, height: viewport.height };
}

// The shape a page is drawn in, read without drawing it.
function pageSize(page: PdfPage): PageSize {
  const viewport = page.getViewport({ scale: SCALE });
  return { width: viewport.width, height: viewport.height };
}

/**
 * A document's pages drawn with pdf.js, so each field's box can sit over the text it was read from. Selecting a field
 * highlights its boxes and scrolls them into view; clicking a box selects its field. An image is one page.
 *
 * Page 1 is drawn before anything shows. Every page has its place in the column from the start, sized like page 1 until
 * its own size is read, and is drawn when it nears the screen (or, with `page`, when it is the one shown), so a 300-page
 * document is not 300 draws. Pages far from the screen are let go and keep their place, so memory stays bounded.
 */
function PageColumn({
  url,
  mime,
  boxes = [],
  selected,
  lit,
  onSelect,
  page,
  startPage,
  className,
}: {
  url: string;
  mime: string;
  boxes?: ViewerBox[];
  selected?: string | null;
  /** Keys highlighted beside the selected one: the other paragraphs of a passage. */
  lit?: string[];
  onSelect?: (key: string) => void;
  /** Shows only this page (1-based), for a viewer with a page stepper; every page in one column when left out. */
  page?: number;
  /** Opens the column scrolled to this page (1-based), for a citation; the other pages stay in reach. */
  startPage?: number;
  className?: string;
}) {
  const [set, setSet] = React.useState<PageSet | null>(null);
  const [drawn, setDrawn] = React.useState<Record<number, DrawnPage>>({});
  const [failed, setFailed] = React.useState<Record<number, true>>({});
  // Pages being drawn now. A page nobody has asked for yet is waiting, not busy, so it is not announced as loading.
  const [drawing, setDrawing] = React.useState<Record<number, true>>({});
  // Each page's own shape, read before it is drawn (and kept when it is let go), so the column is laid out true.
  const [sizes, setSizes] = React.useState<Record<number, PageSize>>({});
  const [measured, setMeasured] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const holder = React.useRef<HTMLDivElement>(null);
  // The pages within the observer's margin of the frame, for letting go of the pages far from it.
  const near = React.useRef(new Set<number>());
  // The set that is on screen: a draw that settles after the document changed or closed belongs to a set that is gone.
  const current = React.useRef<PageSet | null>(null);

  React.useEffect(() => {
    let live = true;
    const show = (opened: PageSet) => {
      current.current = opened;
      setDrawn({ 1: opened.first });
      setSet(opened);
    };
    current.current = null;
    setSet(null);
    setDrawn({});
    setFailed({});
    setDrawing({});
    setSizes({});
    setMeasured(false);
    near.current.clear();
    setError(null);
    if (mime.startsWith('image/')) {
      const img = new Image();
      img.onload = () => live && show(onePage({ src: url, width: img.naturalWidth, height: img.naturalHeight }));
      img.onerror = () => live && setError('The image could not be shown.');
      img.src = url;
      return () => {
        live = false;
      };
    }
    // pdf.js 6 frees a document through the task that loaded it; the document itself has no destroy.
    let task: { promise: Promise<unknown>; destroy(): Promise<void> } | null = null;
    (async () => {
      const pdfjs = await import('pdfjs-dist');
      pdfjs.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url).toString();
      // Uploaded documents are untrusted. Pages are drawn to a canvas with no annotation layer, which is where PDF.js
      // binds a document's scripts, and XFA forms (which render as HTML) stay off whatever the library's default.
      task = pdfjs.getDocument({ url, enableXfa: false });
      const doc = (await task.promise) as unknown as PdfDoc;
      const opened = await openPages(doc, paintPage, pageSize);
      if (live) show(opened);
    })().catch((e: Error) => live && setError(`The document could not be shown: ${e.message}`));
    return () => {
      live = false;
      void task?.destroy();
    };
  }, [url, mime]);

  // Draws page n, or marks it failed so its place offers a retry. A new attempt clears an earlier failure first.
  const want = React.useCallback(
    (n: number) => {
      if (!set) return;
      setFailed((f) => {
        if (!f[n]) return f;
        const next = { ...f };
        delete next[n];
        return next;
      });
      setDrawing((d) => (d[n] ? d : { ...d, [n]: true }));
      const settled = () =>
        setDrawing((d) => {
          if (!d[n]) return d;
          const next = { ...d };
          delete next[n];
          return next;
        });
      set.draw(n).then(
        (p) => {
          if (current.current !== set) return;
          if (p) {
            setDrawn((d) => (d[n] ? d : { ...d, [n]: p }));
            setSizes((s) => (s[n] ? s : { ...s, [n]: { width: p.width, height: p.height } }));
          }
          settled();
        },
        () => {
          if (current.current !== set) return;
          setFailed((f) => ({ ...f, [n]: true }));
          settled();
        },
      );
    },
    [set],
  );

  // Draws the pages that are shown: the stepped page and the one after it, or each page as it nears the scroll frame.
  React.useEffect(() => {
    if (!set) return;
    if (page) {
      want(page);
      want(page + 1);
      return () => {
        set.cancel(page);
        set.cancel(page + 1);
      };
    }
    // A screenful ahead and behind is drawn, so a page is there before it scrolls into the frame.
    const watch = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          const n = Number((e.target as HTMLElement).dataset.page);
          if (e.isIntersecting) {
            near.current.add(n);
            want(n);
          } else {
            near.current.delete(n);
            set.cancel(n);
          }
        }
      },
      { root: holder.current, rootMargin: '100% 0px' },
    );
    holder.current?.querySelectorAll('[data-page]').forEach((el) => watch.observe(el));
    return () => {
      watch.disconnect();
      near.current.clear();
    };
  }, [set, page, want]);

  // Every page's own size is read in the background (a stepper shows one page and needs none of this), so a place is the
  // height its page will be and the column does not shift as pages are drawn.
  React.useEffect(() => {
    if (!set || page) return;
    let live = true;
    void set
      .measure(
        (batch) => live && setSizes((s) => ({ ...batch, ...s })),
        () => !live,
      )
      .then(() => live && setMeasured(true));
    return () => {
      live = false;
    };
  }, [set, page]);

  // Lets go of the drawn pages farthest from the one in view once more than KEEP_DRAWN are held. Their places keep their
  // height; one that comes back near the frame is drawn again. Page 1 is not counted: the set keeps it to size the rest.
  React.useEffect(() => {
    if (!set) return;
    const held = Object.keys(drawn).map(Number).filter((n) => n !== 1);
    if (held.length <= KEEP_DRAWN) return;
    const seen = [...near.current].sort((a, b) => a - b);
    const inView = page ?? seen[Math.floor(seen.length / 2)] ?? 1;
    const out = pagesToFree(held, inView, KEEP_DRAWN).filter((n) => !near.current.has(n) && n !== page && n !== (page ?? 0) + 1);
    if (!out.length) return;
    out.forEach((n) => set.release(n));
    setDrawn((d) => {
      const next = { ...d };
      out.forEach((n) => delete next[n]);
      return next;
    });
  }, [set, drawn, page]);

  // The column above a box is laid out true once every page above it is measured or drawn; until then a place is a guess
  // from page 1 and a scroll to the box would land short (or long) on a document with pages of other sizes.
  const target = selected ? boxes.find((b) => b.key === selected) : undefined;
  let settled = !target || !!page || measured;
  if (!settled && target) {
    settled = true;
    for (let n = 2; n < target.page; n++) {
      if (!sizes[n]) {
        settled = false;
        break;
      }
    }
  }

  // A citation's page is scrolled to once, when every page above it is measured or drawn, so the place it lands on is true.
  const landed = React.useRef<string | null>(null);
  let startSettled = !!set && !page && !!startPage && startPage <= set.count;
  if (startSettled && !measured) for (let n = 2; n < (startPage ?? 0); n++) if (!sizes[n]) startSettled = false;
  React.useEffect(() => {
    if (!startSettled || !startPage || landed.current === `${url}#${startPage}`) return;
    landed.current = `${url}#${startPage}`;
    // The column scrolls inside its frame; scrollIntoView would also move the page around it.
    const frame = holder.current;
    const place = frame?.querySelector(`[data-page="${startPage}"]`);
    if (frame && place) frame.scrollTop += place.getBoundingClientRect().top - frame.getBoundingClientRect().top - 12;
  }, [startSettled, startPage, url]);

  React.useEffect(() => {
    if (!selected || !holder.current || !settled) return;
    holder.current.querySelector(`[data-box-key="${CSS.escape(selected)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [selected, set, settled]);

  if (error) return <p className={cn('flex items-center justify-center rounded-lg border p-6 text-sm text-destructive-text', className)}>{error}</p>;
  if (!set)
    return (
      <div className={cn('flex items-center justify-center rounded-lg border bg-muted/30', className)} aria-busy="true">
        <Loader2 className="size-5 animate-spin text-muted-foreground" />
      </div>
    );
  const numbers = page ? (page <= set.count ? [page] : []) : Array.from({ length: set.count }, (_, i) => i + 1);
  // A page's place has its own shape once read (or drawn), and page 1's until then, so the column has its length from the start.
  const sizeOf = (n: number): PageSize => drawn[n] ?? sizes[n] ?? set.first;
  return (
    <div ref={holder} className={cn('flex flex-col gap-3 overflow-auto rounded-lg border bg-muted/30 p-3', className)} data-testid="document-viewer">
      {numbers.map((n) => (
        // A drawn page is the PDF's own white; a place waiting for its page is a muted block, so it does not read as a blank sheet in dark mode.
        // shrink-0: an overflow-hidden flex item has no minimum height, so in the bounded column every place would squeeze to fit the frame.
        <div key={n} className={cn('relative w-full shrink-0 overflow-hidden rounded-sm shadow-xs', drawn[n] ? 'bg-white' : 'bg-muted')} style={{ aspectRatio: `${sizeOf(n).width} / ${sizeOf(n).height}` }} data-testid={`viewer-page-${n}`} data-page={n} aria-busy={drawing[n] && !drawn[n] ? true : undefined}>
          {drawn[n] ? (
            // eslint-disable-next-line @next/next/no-img-element -- a rendered page held in memory
            <img src={drawn[n].src} alt={`Page ${n}`} className="absolute inset-0 size-full" />
          ) : (
            failed[n] && (
              <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-3 text-center" data-testid={`viewer-page-${n}-failed`}>
                <p className="text-sm text-destructive-text">Page {n} could not be drawn.</p>
                <Button type="button" size="sm" variant="outline" onClick={() => want(n)}>
                  Try again
                </Button>
              </div>
            )
          )}
          {boxes
            .filter((b) => b.page === n)
            .map((b, j) => (
              <button
                key={`${b.key}-${j}`}
                type="button"
                aria-label={b.label ?? `Select ${b.key} on page ${b.page}`}
                data-box-key={b.key}
                data-selected={selected === b.key || lit?.includes(b.key) ? 'true' : 'false'}
                onClick={() => onSelect?.(b.key)}
                className={cn(
                  'absolute rounded-[2px] border-2 transition-colors',
                  // A Word file or deck has no finer place than its page: until chosen, a whole-page box would only tint it.
                  b.w >= 0.99 && b.h >= 0.99 && selected !== b.key && !lit?.includes(b.key)
                    ? 'border-transparent bg-transparent'
                    : b.check
                      ? 'border-warning/80 bg-warning/15'
                      : 'border-primary/60 bg-primary/10',
                  (selected === b.key || lit?.includes(b.key)) && 'border-primary bg-primary/25 ring-2 ring-primary/40',
                )}
                style={{ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` }}
              />
            ))}
        </div>
      ))}
    </div>
  );
}

/**
 * The one viewer: every surface that shows a document (Files, the chat widget, the read check, the Knowledge sheet and
 * page) draws it here, and `previewKind` decides how. A PDF is its pages and a picture is one page, with each field's box
 * over the text it was read from; text is a mono block; markdown is drawn through the safe setting; a CSV is a table of
 * its first rows; anything else says why it has no preview and offers `action` (the download). `url` is the file's
 * bytes as a link the browser can read; `text` stands in for it when a document's text is held already.
 */
export function DocumentViewer({
  url,
  text,
  mime,
  name,
  boxes,
  selected,
  lit,
  onSelect,
  page,
  startPage,
  action,
  className,
}: {
  url?: string;
  text?: string;
  mime: string;
  name?: string;
  boxes?: ViewerBox[];
  selected?: string | null;
  /** Keys highlighted beside the selected one: the other paragraphs of a passage. */
  lit?: string[];
  onSelect?: (key: string) => void;
  page?: number;
  startPage?: number;
  /** The way to open a file this viewer cannot draw, or the rest of one it cut: the file's download button. */
  action?: React.ReactNode;
  className?: string;
}) {
  const kind = previewKind(mime, name);
  // Text held already is drawn as what its type says (markdown stays markdown) and as plain text when the type is not a text one.
  const drawnAs = text !== undefined && kind !== 'markdown' && kind !== 'csv' ? 'text' : kind;
  switch (drawnAs) {
    case 'pages':
    case 'image':
      if (!url)
        return (
          <div className={cn('flex items-center justify-center rounded-lg border bg-muted/30', className)} aria-busy="true">
            <Loader2 className="size-5 animate-spin text-muted-foreground" />
          </div>
        );
      return <PageColumn url={url} mime={mime} boxes={boxes} selected={selected} lit={lit} onSelect={onSelect} page={page} startPage={startPage} className={className} />;
    case 'text':
    case 'markdown':
      return <TextDocument url={url} text={text} kind={drawnAs} action={action} className={className} />;
    case 'csv':
      return <CsvDocument url={url} text={text} action={action} className={className} />;
    default:
      return <NoPreview mime={mime} name={name} action={action} className={className} />;
  }
}
