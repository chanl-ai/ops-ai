/** One page of a document, drawn once to an image. */
export type DrawnPage = { src: string; width: number; height: number };

/** A page's shape, as drawn: what lays the column out before the page is drawn. */
export type PageSize = { width: number; height: number };

/** What the viewer needs of a PDF: how many pages it has and each one on request (pdf.js's document, or a stand-in). */
export type PageSource<P> = { numPages: number; getPage(n: number): Promise<P> };

/** Pages whose sizes are reported together, so a 300-page document is laid out in a dozen renders and not 300. */
const SIZES_PER_REPORT = 25;

export type PageSet = {
  count: number;
  /** Page 1, drawn: the viewer sizes every page that is not measured or drawn yet from it. */
  first: DrawnPage;
  /** Draws page n once and keeps it; asking again gives the same page. `null` when the page left the screen before its turn, or n is past the end. */
  draw(n: number): Promise<DrawnPage | null>;
  /** Drops page n if it has not started drawing, so a page scrolled past in a fast scroll costs nothing. */
  cancel(n: number): void;
  /** Forgets a drawn page so its picture can be freed; asking for it again draws it again. Page 1 stays: it sizes the rest. */
  release(n: number): void;
  /**
   * Reads every other page's size without drawing it, reporting them in batches; a page that cannot be read is left out.
   * Stops at once when `closed()` says the document is gone, so closing a long document does not read it to the end.
   */
  measure(report: (sizes: Record<number, PageSize>) => void, closed: () => boolean): Promise<void>;
};

/** A picture is a document of one page. */
export function onePage(first: DrawnPage): PageSet {
  return { count: 1, first, draw: async (n) => (n === 1 ? first : null), cancel() {}, release() {}, measure: async () => {} };
}

/**
 * Opens a document by drawing page 1 only, so a long document shows at once; the rest are drawn when `draw` asks, one
 * at a time in the order asked, because drawing is the slow step and a scroll through 300 pages must not queue 300.
 * `size` reads a page's shape without drawing it.
 */
export async function openPages<P>(doc: PageSource<P>, paint: (page: P) => Promise<DrawnPage>, size: (page: P) => PageSize): Promise<PageSet> {
  const first = await paint(await doc.getPage(1));
  const asked = new Map<number, Promise<DrawnPage | null>>([[1, Promise.resolve(first)]]);
  const wanted = new Set<number>();
  let tail: Promise<unknown> = Promise.resolve();
  return {
    count: doc.numPages,
    first,
    draw(n) {
      if (!Number.isInteger(n) || n < 1 || n > doc.numPages) return Promise.resolve(null);
      wanted.add(n);
      const have = asked.get(n);
      if (have) return have;
      // A page that did not draw (left the screen, or failed) is forgotten, so asking again tries again.
      const turn = tail.then(async () => {
        if (wanted.has(n)) return paint(await doc.getPage(n));
        asked.delete(n);
        return null;
      });
      // A failed draw must not stop the pages behind it.
      tail = turn.then(undefined, () => void asked.delete(n));
      asked.set(n, turn);
      return turn;
    },
    cancel(n) {
      wanted.delete(n);
    },
    release(n) {
      if (n === 1) return;
      wanted.delete(n);
      asked.delete(n);
    },
    async measure(report, closed) {
      let batch: Record<number, PageSize> = {};
      let held = 0;
      for (let n = 2; n <= doc.numPages; n++) {
        if (closed()) return;
        try {
          batch[n] = size(await doc.getPage(n));
          held++;
        } catch {
          // A page that cannot be read keeps page 1's shape until it is drawn, or fails to draw.
        }
        if (held === SIZES_PER_REPORT) {
          report(batch);
          batch = {};
          held = 0;
        }
      }
      if (held && !closed()) report(batch);
    },
  };
}

/**
 * Which drawn pages to free when more than `keep` are held: the ones farthest from the page in view, and of two as far
 * the earlier one, because a read moves forward.
 */
export function pagesToFree(held: number[], inView: number, keep: number): number[] {
  if (held.length <= keep) return [];
  return [...held].sort((a, b) => Math.abs(b - inView) - Math.abs(a - inView) || a - b).slice(0, held.length - keep);
}
