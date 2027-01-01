/** What `LeaveGuard` decides without the page: whether a link leaves what is being edited, and what several editors held together hold. */

/** How a page that saves itself stores its change before the person leaves (`useAutosave().leave`). */
export interface LeaveSave {
  /** Resolves once the save has ended: true when the change is stored. */
  save: () => Promise<boolean>;
  /** The change can be sent: it is valid, and nobody else saved first. */
  canSave: boolean;
  /** The last save of this change did not go through. */
  failed: boolean;
}

export interface Unsaved extends LeaveSave {
  unsaved: boolean;
  /** What is still on its way up, which no save stores: the question names it. */
  uploading?: string;
}

/**
 * Whether going from `here` to `there` takes the person off what they are editing. `within` names a path whose sub-pages
 * share it; `param` names the query parameter that says what is open, which a link to the same path can drop.
 */
export function leaves(here: URL, there: URL, { within, param }: { within?: string; param?: string } = {}): boolean {
  // Another site is the browser's own question.
  if (there.origin !== here.origin) return false;
  if (there.pathname === here.pathname) return !!param && there.searchParams.get(param) !== here.searchParams.get(param);
  return !(within && (there.pathname === within || there.pathname.startsWith(`${within}/`)));
}

/** A page with unsaved work, asked about a move made in code: true when it took the move over. */
type Hold = (href: string, then?: () => void) => boolean;
const holds = new Set<Hold>();

export function holdLeaving(hold: Hold): () => void {
  holds.add(hold);
  return () => void holds.delete(hold);
}

/**
 * Ask before navigating in code, which no click on a link announces. True: the page saves or asks, then goes itself, or
 * does `then` in place of going, for an action that ends what a save needs.
 */
export function heldByPage(href: string, then?: () => void): boolean {
  return [...holds].some((hold) => hold(href, then));
}

/** Move, with whatever the move stores on the way, only once no page holds it: a person who stays leaves no trace. */
export function goUnlessHeld(href: string, go: () => void): void {
  if (!heldByPage(href, go)) go();
}

/**
 * For an act that makes, sends or deletes something and then leaves. Held, the page saves or asks first and runs the act
 * itself, so a person who stays has had nothing done; `whenDone` settles as it starts, for a box that clears only then.
 * `asked` tells the act the question is settled, so it does not ask a second time on its way out.
 */
export function askFirst(href: string, act: (asked: boolean) => unknown): { whenDone: Promise<void> } | undefined {
  let started = () => {};
  const whenDone = new Promise<void>((done) => (started = done));
  if (heldByPage(href, () => (started(), void act(true)))) return { whenDone };
  void act(false);
}

/** Several editors on one page, held as one: every one with unsaved work is saved, and all must take it. */
export function together(open: Unsaved[]): Unsaved {
  const waiting = open.filter((u) => u.unsaved);
  return {
    unsaved: waiting.length > 0,
    failed: waiting.some((u) => u.failed),
    canSave: waiting.every((u) => u.canSave),
    uploading: waiting.find((u) => u.uploading)?.uploading,
    save: async () => (await Promise.all(waiting.map((u) => u.save()))).every(Boolean),
  };
}
