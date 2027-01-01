// How often a reply in flight is drawn. Each draw parses the whole answer as markdown, and text arrives in far more
// pieces than a screen needs: drawing every one blocks the page, so its Stop button answers seconds late.

/** Runs `fn` after `ms`; the returned function cancels it. */
export type Schedule = (fn: () => void, ms: number) => () => void;

const timer: Schedule = (fn, ms) => {
  const t = setTimeout(fn, ms);
  return () => clearTimeout(t);
};

/** The wait before gathered text is drawn: a tenth of a second, longer as a draw of the answer costs more. */
const gap = (length: number) => Math.min(400, Math.max(100, length / 40));

export function pacedDraws(draw: () => void, schedule: Schedule = timer) {
  let cancel: (() => void) | undefined;
  return {
    /** More text arrived, for an answer now `length` long: it is drawn with whatever else arrives during the wait. */
    soon(length: number) {
      if (cancel) return;
      cancel = schedule(() => {
        cancel = undefined;
        draw();
      }, gap(length));
    },
    /** Draws at once, and with it any text still waiting: for everything that is not one more piece of text. */
    now() {
      cancel?.();
      cancel = undefined;
      draw();
    },
  };
}
