/**
 * An open deck: the slides on the page, their undo, and the saving of both. A save sends the difference between the
 * slides last read and those on the page (deck.ts), reads the deck again and joins what others changed meanwhile.
 */
import type { DeckRequest, EditReply, Layout, WrittenItem } from '../types/written.ts';
import { changesOf, merged, newIds, sameSlide, slidesOf, wrongWith, type DeckClash, type DeckSlide, type HeldSlide } from './deck.ts';
import type { SaverState } from './saver.ts';

/** How long after the last keystroke a save starts, and how soon one that found no answer is tried again. */
const WAIT_MS = 800;
const AGAIN_MS = 5_000;
/** Typing in one place within this time is one step of the undo. */
const ONE_STEP_MS = 1_000;
const STEPS = 100;

export interface DeckState {
  slides: DeckSlide[];
  status: SaverState['status'];
  /** Why something is not saved, in words. */
  detail: string | null;
  version: number;
  mayEdit: boolean;
  clashes: DeckClash[];
  undo: boolean;
  redo: boolean;
}

interface Step {
  before: DeckSlide[];
  after: DeckSlide[];
  tag?: string;
  at: number;
}

export interface DeckSaverOptions {
  item: WrittenItem;
  layouts: Layout[];
  sittingId: string;
  send: (request: DeckRequest) => Promise<EditReply>;
  read: () => Promise<WrittenItem>;
  wait?: number;
}

export class DeckSaver {
  private base: HeldSlide[];
  private revision: number;
  /** The key a stored slide goes by on the page, for those added here. */
  private readonly keys = new Map<string, string>();
  private readonly undos: Step[] = [];
  private redos: Step[] = [];
  private timer: ReturnType<typeof setTimeout> | undefined;
  private running: Promise<boolean> | null = null;
  /** What was sent and never answered: the service may hold it. */
  private unanswered: DeckSlide[] | null = null;
  private readonly heard = new Set<() => void>();
  private held: DeckState;
  private readonly options: DeckSaverOptions;

  constructor(options: DeckSaverOptions) {
    this.options = options;
    const { item, layouts } = options;
    this.base = slidesOf(item, layouts);
    this.revision = item.revision;
    this.held = { slides: this.base, status: 'saved', detail: null, version: item.version ?? 0, mayEdit: item.mayEdit, clashes: [], undo: false, redo: false };
  }

  readonly state = (): DeckState => this.held;
  readonly subscribe = (listener: () => void) => {
    this.heard.add(listener);
    return () => void this.heard.delete(listener);
  };

  private say(change: Partial<DeckState>) {
    this.held = { ...this.held, ...change, undo: this.undos.length > 0, redo: this.redos.length > 0 };
    for (const listener of this.heard) listener();
  }

  /** The page's new slides. Changes with one `tag`, made without a pause, are undone together. */
  change(next: DeckSlide[], tag?: string) {
    const before = this.held.slides;
    if (next === before || !this.held.mayEdit) return;
    const last = this.undos.at(-1);
    const now = Date.now();
    if (tag && last?.tag === tag && now - last.at < ONE_STEP_MS) Object.assign(last, { after: next, at: now });
    else this.undos.push({ before, after: next, tag, at: now });
    if (this.undos.length > STEPS) this.undos.shift();
    this.redos = [];
    this.show(next);
  }

  private show(slides: DeckSlide[]) {
    this.say({ slides, status: this.running ? 'saving' : 'unsaved' });
    this.later(this.options.wait ?? WAIT_MS);
  }

  /** What others changed since stays: only the step itself is taken back. */
  undo() {
    const step = this.undos.pop();
    if (!step) return;
    this.redos.push(step);
    this.show(merged(step.after, this.held.slides, step.before).slides);
  }

  redo() {
    const step = this.redos.pop();
    if (!step) return;
    this.undos.push({ ...step, tag: undefined });
    this.show(merged(step.before, this.held.slides, step.after).slides);
  }

  choose(key: string, which: 'mine' | 'theirs') {
    const clash = this.held.clashes.find((c) => c.key === key);
    if (!clash) return;
    this.say({ clashes: this.held.clashes.filter((c) => c !== clash) });
    if (which === 'theirs') this.change(this.held.slides.map((s) => (s.key === key ? { ...clash.theirs, key } : s)));
    void this.flush();
  }

  /** The page's key of a stored slide, or of the one a stored part stands on. */
  keyOf(id: string): string | undefined {
    return this.base.find((s) => s.id === id || Object.values(s.ids).includes(id))?.key;
  }

  /** A newer version read elsewhere on the page. */
  receive(item: WrittenItem) {
    if (this.running || item.revision <= this.revision) return;
    this.join(this.base, item);
    this.settle();
  }

  private join(from: DeckSlide[], item: WrittenItem) {
    const theirs = slidesOf(item, this.options.layouts, this.keys);
    const { slides, clashes } = merged(from, this.held.slides, theirs);
    this.base = theirs;
    this.revision = item.revision;
    const waiting = this.held.clashes.filter((c) => slides.some((s) => s.key === c.key) && !clashes.some((n) => n.key === c.key));
    this.say({ slides, version: item.version ?? this.held.version, mayEdit: item.mayEdit, clashes: [...waiting, ...clashes] });
  }

  /** The slides that can be stored now. One that cannot, or waits for a choice, goes as it is stored. */
  private sendable(): { slides: DeckSlide[]; why: string | null } {
    let why: string | null = null;
    const slides = this.held.slides.flatMap((slide, i) => {
      const stored = this.base.find((s) => s.key === slide.key);
      if (stored && sameSlide(stored, slide)) return [stored];
      const wrong = this.held.clashes.some((c) => c.key === slide.key) ? 'someone else changed it too' : wrongWith(slide, this.options.layouts);
      if (!wrong) return [slide];
      why ??= `Slide ${i + 1}: ${wrong}.`;
      return stored ? [stored] : [];
    });
    return { slides, why };
  }

  private settle(): boolean {
    const { slides, why } = this.sendable();
    const left = changesOf(this.base, slides).length > 0;
    this.say(why ? { status: 'stale', detail: why } : { status: left ? 'unsaved' : 'saved', detail: null });
    if (left) this.later(this.options.wait ?? WAIT_MS);
    return !why && !left;
  }

  private later(ms: number) {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.flush(), ms);
  }

  /** Stores everything typed. False when something is still only on the page. */
  flush(): Promise<boolean> {
    clearTimeout(this.timer);
    this.running ??= this.run().finally(() => {
      this.running = null;
    });
    return this.running;
  }

  close() {
    clearTimeout(this.timer);
  }

  private async run(): Promise<boolean> {
    // Typing goes on during a save, and a clash with a newer version is joined and sent again.
    for (let turn = 0; turn < 8; turn++) {
      const { slides: sent } = this.sendable();
      const ops = changesOf(this.base, sent);
      if (!ops.length && !this.unanswered) return this.settle();
      this.say({ status: 'saving', detail: null });
      try {
        if (this.unanswered) {
          await this.recognise(this.unanswered);
          continue;
        }
        const reply = await this.options.send({ baseRevision: this.revision, ops, sittingId: this.options.sittingId });
        for (const [id, key] of newIds(this.base, sent, reply.ids ?? reply.changed, reply.others)) this.keys.set(id, key);
        // Stored, whatever the read after it says.
        this.unanswered = sent;
        const item = await this.options.read();
        this.unanswered = null;
        this.join(sent, item);
      } catch (e) {
        const { status, message } = e as { status?: number; message?: string };
        if (status === 409) {
          try {
            this.join(this.base, await this.options.read());
            continue;
          } catch {
            // Falls through to the retry below.
          }
        } else if (status && status >= 400 && status < 500 && status !== 429) {
          this.say({ status: 'stale', detail: message ?? null });
          return false;
        } else if (!this.unanswered) this.unanswered = sent;
        this.say({ status: 'failed', detail: 'It will be sent again.' });
        this.later(AGAIN_MS);
        return false;
      }
    }
    return this.settle();
  }

  /** Reads what became of a save that got no answer. Slides it added are known again by what they hold. */
  private async recognise(sent: DeckSlide[]) {
    const item = await this.options.read();
    const stored = new Set(this.base.map((s) => s.key));
    const fresh = sent.filter((s) => !stored.has(s.key) && ![...this.keys.values()].includes(s.key));
    for (const slide of slidesOf(item, this.options.layouts, this.keys)) {
      if (stored.has(slide.key) || this.keys.has(slide.id)) continue;
      const at = fresh.findIndex((s) => sameSlide(s, slide));
      if (at >= 0) this.keys.set(slide.id, fresh.splice(at, 1)[0].key);
    }
    this.unanswered = null;
    this.join(item.revision > this.revision ? sent : this.base, item);
  }
}
