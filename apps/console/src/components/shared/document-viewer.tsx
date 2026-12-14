'use client';

import * as React from 'react';
import { Loader2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

import { onePage, openPages, type DrawnPage, type PageSet } from './document-pages';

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
async function paintPage(page: PdfPage): Promise<DrawnPage> {
  const viewport = page.getViewport({ scale: 2 });
  const canvas = document.createElement('canvas');
  canvas.width = viewport.width;
  canvas.height = viewport.height;
  await page.render({ canvasContext: canvas.getContext('2d')!, viewport }).promise;
  return { src: canvas.toDataURL('image/png'), width: viewport.width, height: viewport.height };
}

/**
 * A document's pages drawn with pdf.js, so each field's box can sit over the text it was read from. Selecting a field
 * highlights its boxes and scrolls them into view; clicking a box selects its field. An image is one page. Shared by
 * the file page and the read check.
 *
 * Page 1 is drawn before anything shows. Every page has its place in the column from the start, sized like page 1, and
 * is drawn when it nears the screen (or, with `page`, when it is the one shown), so a 300-page document is not 300 draws.
 */
export function DocumentViewer({
  url,
  mime,
  boxes = [],
  selected,
  onSelect,
  page,
  className,
}: {
  url: string;
  mime: string;
  boxes?: ViewerBox[];
  selected?: string | null;
  onSelect?: (key: string) => void;
  /** Shows only this page (1-based), for a viewer with a page stepper; every page in one column when left out. */
  page?: number;
  className?: string;
}) {
  const [set, setSet] = React.useState<PageSet | null>(null);
  const [drawn, setDrawn] = React.useState<Record<number, DrawnPage>>({});
  const [failed, setFailed] = React.useState<Record<number, true>>({});
  // Pages being drawn now. A page nobody has asked for yet is waiting, not busy, so it is not announced as loading.
  const [drawing, setDrawing] = React.useState<Record<number, true>>({});
  const [error, setError] = React.useState<string | null>(null);
  const holder = React.useRef<HTMLDivElement>(null);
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
      const opened = await openPages(doc, paintPage);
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
          if (p) setDrawn((d) => (d[n] ? d : { ...d, [n]: p }));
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
          if (e.isIntersecting) want(n);
          else set.cancel(n);
        }
      },
      { root: holder.current, rootMargin: '100% 0px' },
    );
    holder.current?.querySelectorAll('[data-page]').forEach((el) => watch.observe(el));
    return () => watch.disconnect();
  }, [set, page, want]);

  React.useEffect(() => {
    if (!selected || !holder.current) return;
    holder.current.querySelector(`[data-box-key="${CSS.escape(selected)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [selected, set]);

  if (error) return <p className={cn('flex items-center justify-center rounded-lg border p-6 text-sm text-destructive-text', className)}>{error}</p>;
  if (!set)
    return (
      <div className={cn('flex items-center justify-center rounded-lg border bg-muted/30', className)} aria-busy="true">
        <Loader2 className="size-5 animate-spin text-muted-foreground" />
      </div>
    );
  const numbers = page ? (page <= set.count ? [page] : []) : Array.from({ length: set.count }, (_, i) => i + 1);
  // A page not drawn yet takes page 1's shape, so the column has its length from the start; it takes its own when drawn.
  const sizeOf = (n: number) => drawn[n] ?? set.first;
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
                data-selected={selected === b.key ? 'true' : 'false'}
                onClick={() => onSelect?.(b.key)}
                className={cn(
                  'absolute rounded-[2px] border-2 transition-colors',
                  // A Word file or deck has no finer place than its page: until chosen, a whole-page box would only tint it.
                  b.w >= 0.99 && b.h >= 0.99 && selected !== b.key
                    ? 'border-transparent bg-transparent'
                    : b.check
                      ? 'border-warning/80 bg-warning/15'
                      : 'border-primary/60 bg-primary/10',
                  selected === b.key && 'border-primary bg-primary/25 ring-2 ring-primary/40',
                )}
                style={{ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` }}
              />
            ))}
        </div>
      ))}
    </div>
  );
}
