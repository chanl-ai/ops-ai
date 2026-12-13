/** One page of a document, drawn once to an image. */
export type DrawnPage = { src: string; width: number; height: number };

/** What the viewer needs of a PDF: how many pages it has and each one on request (pdf.js's document, or a stand-in). */
export type PageSource<P> = { numPages: number; getPage(n: number): Promise<P> };

export type PageSet = {
  count: number;
  /** Page 1, drawn: the viewer sizes every page that is not drawn yet from it. */
  first: DrawnPage;
  /** Draws page n once and keeps it; asking again gives the same page. `null` when the page left the screen before its turn, or n is past the end. */
  draw(n: number): Promise<DrawnPage | null>;
  /** Drops page n if it has not started drawing, so a page scrolled past in a fast scroll costs nothing. */
  cancel(n: number): void;
};

/** A picture is a document of one page. */
export function onePage(first: DrawnPage): PageSet {
  return { count: 1, first, draw: async (n) => (n === 1 ? first : null), cancel() {} };
}

/**
 * Opens a document by drawing page 1 only, so a long document shows at once; the rest are drawn when `draw` asks, one
 * at a time in the order asked, because drawing is the slow step and a scroll through 300 pages must not queue 300.
 */
export async function openPages<P>(doc: PageSource<P>, paint: (page: P) => Promise<DrawnPage>): Promise<PageSet> {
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
  };
}
