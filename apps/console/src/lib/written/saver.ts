/**
 * Keeps an open document and its stored pieces the same: one request at a time, only the pieces that changed, and a
 * newer version from elsewhere brought in without touching what the person is writing.
 *
 * `useAutosave` saves a whole record and stops when someone else saved first. A document is saved by piece and goes on
 * after another person's change, which is why it has a queue of its own. Free of React so `node --test` drives it.
 */
import type { EditorState, Transaction } from '@tiptap/pm/state';

import type { EditReply, EditRequest, PageZones, Piece, StoredPiece, WrittenItem, Zone } from '../types/written.ts';
import { zonesArrived, zonesTyped } from './fresh.ts';
import { incoming, shown, type Conflict } from './merge.ts';
import { applied, changes, heldOf, madeBy, storedOf, type Batch, type Held, type Placed } from './ops.ts';
import { blocksOf, sameOf } from './pieces.ts';
import { refusedKey, type Refused } from './refused.ts';
import { keyedApart } from './walk.ts';
import { saidOf, wholeFrom, type Said } from './whole.ts';
import { changedZones, emptyZone, sameZone, zonesOf, type ZoneName } from './zones.ts';

/** The page's editor, as the saver needs it. */
export interface Page {
  readonly state: EditorState;
  dispatch(tr: Transaction): void;
}

export interface SaverState {
  status: 'saved' | 'unsaved' | 'saving' | 'failed' | 'stale';
  /** Why the last save did not go through, in the service's words. */
  detail: string | null;
  version: number | undefined;
  /** When the newest save heard of was made; a {date} in a header or footer reads as its day. */
  updatedAt?: string;
  mayEdit: boolean;
  conflicts: Conflict[];
  /** The blocks the service will not store as they are. The rest of the document is saved without them. */
  refused: Refused[];
  /** No save could store what is left on the page: the document is full. */
  full: boolean;
  /** Header and footer zones typed here and not yet stored; null when all are. */
  page: Partial<PageZones> | null;
  /** One of them was changed elsewhere too. Nothing of it is sent until the person chooses. */
  pageClash: boolean;
}

export interface SaverOptions {
  item: WrittenItem;
  /** One id for the time this document is open, so its saves group as one sitting. */
  sittingId: string;
  page: Page;
  send: (request: EditRequest) => Promise<EditReply>;
  read: () => Promise<WrittenItem>;
  onState?: (state: SaverState) => void;
  /** Something the person should know that needs no answer. */
  onNotice?: (text: string) => void;
  /** A title or page settings the service sent with a save, which the page shows outside the editor. */
  onSaid?: (said: Said) => void;
  /** How long typing pauses before a save, and the longest a change waits while typing goes on. */
  pauseMs?: number;
  longestMs?: number;
}

/** Another person can save between a refusal and the next try; past this many in a row the person is told. */
const TRIES = 3;
/** Past this many refused calls in one save it stops and says so, in place of sending on and on. */
const MOST_REFUSED = 20;
/** The service's limits: the parts one document holds, which is also the operations one call takes. */
const MOST_PARTS = 5000;
const NO_ROOM_FOR_PARTS = 'Not saved: a document holds 5,000 parts at most.';
const TOO_LARGE = 'What you added is not saved: the document would be too large. Remove some of it.';

const PAGE_PICTURE = 'The header or footer is not saved. Its picture could not be used: remove it or add another.';
/** The service may have stored the change: no answer, or an answer that says nothing about it. */
const uncertain = (e: unknown) => {
  const status = (e as { status?: number })?.status;
  return status === undefined || status >= 500 || status === 408 || status === 429;
};
const reason = (e: unknown) => {
  if ((e as { status?: number })?.status === undefined) return 'The service did not answer.';
  return (e as { code?: string }).code === 'invalid_piece' ? whyRefused(e) : (e as Error).message;
};
/** Why a part was refused, in a few words. What the service says of an invalid part is written for a developer. */
function whyRefused(e: unknown): string {
  const { code, details, message } = e as Error & { code?: string; details?: { reason?: string } };
  const said = details?.reason ?? message;
  const most = /at most (\d+) characters/.exec(said);
  if (most) return `Too long: ${most[1]} characters at most.`;
  return code === 'invalid_piece' ? 'This part can’t be saved as it is.' : said;
}

/** Why a header or footer was refused, naming the limit that was passed. */
export function headerRefused(e: unknown): string {
  const { details, message } = e as Error & { details?: { reason?: string } };
  const said = details?.reason ?? message;
  const long = /at most (\d+) characters/.exec(said)?.[1];
  const pieces = /\.(?:left|center|right)\.\d+: List should have at most (\d+) items/.exec(said)?.[1];
  const lines = /\.(?:left|center|right): List should have at most (\d+) items/.exec(said)?.[1];
  const why = long ? `Its text is too long: ${long} characters at most.`
    : pieces ? `One line holds too many pieces: ${pieces} at most. Use less bold and italic, or fewer fields.`
    : lines ? `Each place takes ${lines} lines at most.`
    : said.includes('holds one picture') ? 'It holds one picture.'
    : 'It can’t be saved as it is.';
  return `The header or footer is not saved. ${why}`;
}

export class DocumentSaver {
  private readonly o: SaverOptions;
  private stored: Held[];
  private revision: number;
  private version: number | undefined;
  private updatedAt: string | undefined;
  private mayEdit: boolean;
  /** The id a block made here was stored under. A block's own key never changes, so undo keeps working. */
  private readonly ids = new Map<string, string>();
  private conflicts = new Map<string, Conflict>();
  /**
   * By block key. `same` is the block as it was refused: once it reads differently it is sent again. A refusal that did
   * not name the operation may be about something outside the block (no room, a picture not checked yet), so it is also
   * tried again when a person asks for a save or leaves, and after another change is stored.
   */
  private readonly refused = new Map<string, { why: string; same: string; named: boolean }>();
  private marked = '[]';
  /** A refusal that names no part: the changes go one at a time, which finds it. */
  private single = false;
  private running: Promise<boolean> | null = null;
  /** A request whose outcome is not known. It is sent again as it was: the service stores the same request once. */
  private unanswered: { request: EditRequest; batch: Batch } | null = null;
  private unplaced: Batch['inserted'] = [];
  private mustRead = false;
  private waiting: WrittenItem | null = null;
  private failure: string | null = null;
  private leaving = false;
  /** The header and footer as last read, and what was typed over them. `base` is what each typed zone was typed over. */
  private zones: PageZones | null;
  private typed: Partial<PageZones> = {};
  private base: Partial<PageZones> = {};
  /** Zones changed both here and elsewhere. Only these wait for the person; the others are saved. */
  private clashed = new Set<keyof PageZones>();
  private pause: ReturnType<typeof setTimeout> | null = null;
  private longest: ReturnType<typeof setTimeout> | null = null;
  private closed = false;

  constructor(options: SaverOptions) {
    this.o = options;
    this.stored = options.item.pieces.map((p) => this.held(p));
    this.revision = options.item.revision;
    this.version = options.item.version;
    this.updatedAt = options.item.updatedAt;
    this.mayEdit = options.item.mayEdit;
    this.zones = options.item.page ? zonesOf(options.item.page) : null;
  }

  get state(): SaverState {
    const status = this.running && !this.failure ? 'saving' : this.failure ? 'failed' : this.unsettled() ? 'stale' : this.dirty() ? 'unsaved' : 'saved';
    const refused = this.refusals();
    const full = this.failure === TOO_LARGE || ([...this.refused.values()].some((r) => r.why === NO_ROOM_FOR_PARTS || r.why === TOO_LARGE) && !this.dirty());
    const page = Object.keys(this.typed).length ? this.typed : null;
    return { status, detail: this.failure ?? refused[0]?.why ?? null, version: this.version, updatedAt: this.updatedAt, mayEdit: this.mayEdit, conflicts: [...this.conflicts.values()], refused, full, page, pageClash: this.clashed.size > 0 };
  }

  /** Something on the page is not stored and will not be until the person does something. */
  private unsettled(): boolean {
    return this.conflicts.size > 0 || this.refused.size > 0 || this.clashed.size > 0;
  }

  /**
   * The header or footer was typed in: the zones sent replace theirs whole. `shown` is what was on screen before this
   * change, where that can be older than what is stored: a box filled on opening does not show a later read.
   */
  setPage(change: Partial<PageZones>, shown?: Partial<PageZones>): void {
    if (this.closed || !this.mayEdit || !this.zones) return;
    const names = Object.keys(change) as (keyof PageZones)[];
    for (const name of names) {
      if (!(name in this.typed)) Object.assign(this.base, { [name]: shown?.[name] ?? this.zones[name] });
    }
    this.typed = { ...this.typed, ...change };
    this.o.page.dispatch(zonesTyped(this.o.page.state.tr, names as ZoneName[]));
    // While a save is on its way, what is stored is not known yet.
    if (!this.unanswered) this.dropStored();
    this.markClashes(names);
    if (this.dirty()) this.plan();
    this.tell();
  }

  /** A header or footer removed by the person, put back as an ordinary save. */
  putBackZone(name: ZoneName, before: Zone): void {
    // It was typed over the removal, so one made elsewhere since is asked about, not written over.
    this.setPage({ [name]: before }, { [name]: emptyZone() });
  }

  /** The person chose between their header or footer and the one saved elsewhere. */
  choosePage(which: 'mine' | 'theirs'): void {
    if (!this.clashed.size || !this.zones) return;
    // Taking theirs puts words from elsewhere on the screen.
    if (which === 'theirs') this.o.page.dispatch(zonesArrived(this.o.page.state.tr, [...this.clashed] as ZoneName[]));
    for (const name of this.clashed) {
      if (which === 'mine') Object.assign(this.base, { [name]: this.zones[name] });
      else {
        delete this.typed[name];
        delete this.base[name];
      }
    }
    this.clashed.clear();
    if (this.dirty()) this.plan();
    this.tell();
  }

  /** Forgets typed zones that read as the stored ones. */
  private dropStored(): void {
    const left = (Object.keys(this.typed) as (keyof PageZones)[]).filter((name) => !sameZone(this.typed[name]!, this.zones![name]));
    this.typed = Object.fromEntries(left.map((name) => [name, this.typed[name]]));
    this.base = Object.fromEntries(left.map((name) => [name, this.base[name]]));
    for (const name of this.clashed) if (!left.includes(name)) this.clashed.delete(name);
  }

  /** A header and footer read from the service. A zone that moved under what is typed is a clash. */
  private takePage(page: WrittenItem['page']): void {
    if (!page?.header || !this.zones) return;
    // Against what the service last gave, never against what is typed over it.
    const changed = changedZones(this.zones, zonesOf(page), Object.keys(this.typed) as ZoneName[]);
    this.zones = zonesOf(page);
    this.dropStored();
    this.markClashes(Object.keys(this.typed) as (keyof PageZones)[]);
    if (changed.length) this.o.page.dispatch(zonesArrived(this.o.page.state.tr, changed));
  }

  /** A typed zone whose start is no longer what is stored waits for the person to choose. */
  private markClashes(names: (keyof PageZones)[]): void {
    for (const name of names) if (name in this.typed && !sameZone(this.base[name]!, this.zones![name])) this.clashed.add(name);
  }

  private refusals(): Refused[] {
    return [...this.refused].map(([key, { why }]) => ({ key, why }));
  }

  private mark(): void {
    const next = this.refusals();
    const said = JSON.stringify(next);
    if (said === this.marked) return;
    this.marked = said;
    this.o.page.dispatch(this.o.page.state.tr.setMeta(refusedKey, next).setMeta('addToHistory', false));
  }

  /** The page changed. */
  edited(): void {
    if (this.closed || !this.mayEdit) return;
    this.apart();
    const here = new Set(this.blocks().map((b) => b.key));
    for (const key of this.conflicts.keys()) if (!here.has(key)) this.conflicts.delete(key);
    if (this.dirty()) this.plan();
    this.mark();
    this.tell();
  }

  /** Saves now, and again until all is stored. False when something is still only on this page. */
  async flush(): Promise<boolean> {
    if (!this.mayEdit) return !this.dirty() && !this.refused.size && !this.clashed.size;
    this.leaving = true;
    try {
      if (this.running && (await this.running)) return true;
      this.forgetUnnamed();
      return await this.save();
    } finally {
      this.leaving = false;
    }
  }

  /** A version read from the service, on opening the page again or while it is open. */
  receive(item: WrittenItem): void {
    if (this.closed || item.revision < this.revision) return;
    if (this.running || this.unanswered || this.mustRead) {
      this.waiting = item;
      return;
    }
    if (item.revision > this.revision) this.take(item);
    // A refusal brings newer parts without the version's number.
    else {
      this.version = item.version ?? this.version;
      this.updatedAt = item.updatedAt ?? this.updatedAt;
    }
    this.takePage(item.page);
    this.mayEdit = item.mayEdit;
    if (!item.mayEdit) this.stopTimers();
    this.edited();
    this.tell();
  }

  /** The person chose a version of a piece that was changed in both places. */
  choose(key: string, which: 'mine' | 'theirs'): void {
    const conflict = this.conflicts.get(key);
    if (!conflict) return;
    this.conflicts.delete(key);
    if (which === 'theirs') {
      const change = { replace: new Map<string, Held>(), remove: new Set<string>(), order: this.blocks().map((b) => b.key), conflicts: this.conflicts, restored: false };
      if (conflict.theirs) change.replace.set(key, this.held(conflict.theirs));
      else {
        change.remove.add(key);
        change.order = change.order.filter((k) => k !== key);
      }
      // The choice is the person's own act, so it can be undone.
      this.o.page.dispatch(shown(this.o.page.state, change).setMeta('addToHistory', true));
    }
    this.edited();
    this.tell();
  }

  close(): void {
    this.closed = true;
    this.stopTimers();
  }

  private held(piece: StoredPiece): Held {
    return heldOf(piece, (p) => this.same(p));
  }

  private same(piece: Piece): string {
    return sameOf(this.o.page.state.schema, piece);
  }

  /** The stored part a block's key stands for, for a part made or split on this page too. */
  idOf(key: string): string {
    return this.ids.get(key) ?? key;
  }

  private blocks(): Placed[] {
    const known = new Set(this.stored.map((h) => h.id));
    return blocksOf(this.o.page.state.doc).map((b) => {
      const id = this.idOf(b.key);
      return { ...b, id: known.has(id) ? id : null };
    });
  }

  private batch(): Batch {
    const blocks = this.blocks();
    let changed = false;
    // What had no room is judged again each time, against the room there is now.
    const byKey = new Map(blocks.map((b) => [b.key, b.same]));
    // Some of a paste too large to store was taken out again: the rest may fit now.
    if ([...this.refused].some(([key, { why }]) => why === TOO_LARGE && !byKey.has(key))) {
      for (const [key, { why }] of this.refused) if (why === TOO_LARGE) changed = this.refused.delete(key);
    }
    for (const [key, { same, why }] of this.refused) if (why === NO_ROOM_FOR_PARTS || (byKey.get(key) ?? '') !== same) changed = this.refused.delete(key);
    const batch = changes(this.stored, blocks, new Set([...this.conflicts.keys(), ...this.refused.keys()]));
    // New parts past what the document holds stay on the page, marked; those before them are saved.
    const over = this.stored.length + batch.inserted.length - batch.ops.filter((o) => o.op === 'delete').length - MOST_PARTS;
    if (over > 0) {
      const added = new Set(batch.inserted.map((i) => i.key));
      for (const b of blocks.filter((b) => added.has(b.key)).slice(-over)) this.refused.set(b.key, { why: NO_ROOM_FOR_PARTS, same: b.same, named: true });
      changed = true;
      batch.inserted = batch.inserted.filter((i) => !this.refused.has(i.key));
    }
    if (changed) this.mark();
    // A part cut and pasted elsewhere stays stored where it was until its copy is stored.
    const waiting = new Set(blocks.filter((b) => b.id === null && this.refused.has(b.key)).map((b) => b.same));
    const held = new Set(this.stored.filter((h) => waiting.has(h.same)).map((h) => h.id));
    // A refused removal or move is left out too.
    const sent = batch.ops.map((o, i) => (o.op === 'insert' || !('id' in o) ? !this.refused.has(batch.of[i].key) : !(o.op === 'delete' && held.has(o.id)) && !this.refused.has(batch.of[i].key)));
    // A move into new columns names them by their `ref`, so it goes only with the insert that makes them.
    const unmade = new Set(batch.ops.flatMap((o, i) => (o.op === 'insert' && o.ref && !sent[i] ? [o.ref] : [])));
    const whole = sent.map((s, i) => {
      const o = batch.ops[i];
      return s && !(o.op === 'move' && o.parent && unmade.has(o.parent));
    });
    return { ...batch, ops: batch.ops.filter((_, i) => whole[i]), of: batch.of.filter((_, i) => whole[i]) };
  }

  /** Puts back in line what was refused without naming an operation. False when there is none. */
  private forgetUnnamed(): boolean {
    let any = false;
    for (const [key, { named }] of this.refused) if (!named) any = this.refused.delete(key);
    if (any) this.mark();
    return any;
  }

  /** Notes which block a refusal is about. False when it does not say and the call held more than one change. */
  private refuse({ batch }: SaverUnanswered, e: unknown): boolean {
    const named = /^ops\[(\d+)\]/.exec((e as { details?: { piece?: string } }).details?.piece ?? '');
    const at = named ? Number(named[1]) : batch.ops.length === 1 ? 0 : null;
    const of = at === null ? undefined : batch.of[at];
    if (!of) return false;
    const { key, same } = of;
    if (this.refused.has(key)) return false;
    this.refused.set(key, { why: whyRefused(e), same, named: !!named });
    this.mark();
    return true;
  }

  /**
   * A call too large to store: what was added is left on the page, marked, and the rest is sent. Added means the new
   * parts; with none, the parts made much longer (at least half as much longer as the longest). False when nothing adds.
   */
  private holdBack({ ops, of }: Batch): boolean {
    let adds = ops.flatMap((o, i) => (o.op === 'insert' ? [i] : []));
    if (!adds.length) {
      const before = new Map(this.stored.map((h) => [h.id, JSON.stringify(h.piece).length]));
      const longer = ops.map((o) => (o.op === 'replace' ? JSON.stringify(o.piece).length - (before.get(o.id) ?? 0) : 0));
      const most = longer.reduce((max, by) => Math.max(max, by), 0);
      adds = longer.flatMap((by, i) => (most > 0 && by >= most / 2 ? [i] : []));
    }
    for (const i of adds) this.refused.set(of[i].key, { why: TOO_LARGE, same: of[i].same, named: false });
    if (adds.length) this.mark();
    return adds.length > 0;
  }

  private dirty(): boolean {
    return this.unanswered !== null || this.batch().ops.length > 0 || this.pageToSend();
  }

  private pageToSend(): boolean {
    return this.zonesToSend().length > 0;
  }

  private zonesToSend(): (keyof PageZones)[] {
    return (Object.keys(this.typed) as (keyof PageZones)[]).filter((name) => !this.clashed.has(name));
  }

  private tell(): void {
    if (!this.closed) this.o.onState?.(this.state);
  }

  private plan(): void {
    if (this.pause) clearTimeout(this.pause);
    const go = () => void this.save();
    this.pause = setTimeout(go, this.o.pauseMs ?? 1_500);
    this.longest ??= setTimeout(go, this.o.longestMs ?? 10_000);
  }

  private stopTimers(): void {
    if (this.pause) clearTimeout(this.pause);
    if (this.longest) clearTimeout(this.longest);
    this.pause = this.longest = null;
  }

  private save(): Promise<boolean> {
    this.stopTimers();
    if (this.running) return this.running;
    if (!this.mayEdit || (!this.dirty() && !this.mustRead)) return Promise.resolve(!this.unsettled());
    this.failure = null;
    this.single = false;
    this.running = this.sendAll().finally(() => {
      this.running = null;
      if (this.waiting && !this.unanswered && !this.mustRead) {
        const item = this.waiting;
        this.waiting = null;
        this.receive(item);
      }
      if (!this.failure && !this.closed && this.dirty()) this.plan();
      this.tell();
    });
    this.tell();
    return this.running;
  }

  private async sendAll(): Promise<boolean> {
    let stored = '';
    let turnedDown = 0;
    let again = false;
    // Zones the service would not take, so the others still go, and why the first was turned away.
    const turnedAway = new Set<keyof PageZones>();
    let pageWhy = '';
    for (let refused = 0; ; ) {
      if (this.mustRead && !(await this.reread())) return false;
      const next = this.unanswered ?? this.request(turnedAway);
      if (!next) return pageWhy ? this.fail(pageWhy) : !this.unsettled();
      this.unanswered = next;
      let reply: EditReply;
      try {
        reply = await this.o.send(next.request);
      } catch (e) {
        if (uncertain(e)) return this.fail(reason(e));
        this.unanswered = null;
        // One part the service will not take is set aside and the rest is sent: a call is stored whole or not at all.
        if ((e as { status?: number }).status === 422) {
          if (++turnedDown > MOST_REFUSED) return this.fail(reason(e));
          const [first] = next.batch.ops;
          if (first?.op === 'setPage') {
            // Zones are sent one at a time to find the one at fault.
            const names = Object.keys(first.page) as (keyof PageZones)[];
            if (names.length > 1) this.single = true;
            else {
              turnedAway.add(names[0]);
              pageWhy ||= (e as { code?: string }).code === 'bad_picture' ? PAGE_PICTURE : headerRefused(e);
            }
            continue;
          }
          if (this.refuse(next, e)) continue;
          // No room for a lot at once: sent one at a time, it would be thousands of calls that each find the same.
          if ((e as { code?: string }).code === 'item_too_large' && next.batch.ops.length > MOST_REFUSED) {
            if (this.holdBack(next.batch)) continue;
            return this.fail(TOO_LARGE);
          }
          if (next.batch.ops.length > 1) {
            this.single = true;
            continue;
          }
          return this.fail(reason(e));
        }
        const stale = (e as { code?: string }).code === 'stale_piece';
        if (!stale || ++refused > TRIES) return this.fail(reason(e));
        // A refusal carries what others wrote; without that the whole document is read.
        if (!this.bring((e as { details?: Moved }).details)) this.mustRead = true;
        continue;
      }
      this.unanswered = null;
      // A change the service answers and does not keep would be sent for ever.
      const sent = JSON.stringify(next.request.ops);
      if (sent === stored) return this.fail('The service did not keep the last change.');
      stored = sent;
      this.settle(next, reply);
      if (this.mustRead && !(await this.reread())) return false;
      // Something else is stored now, which may have made room for what was refused. Once, so it cannot go round.
      if (!again && this.forgetUnnamed()) {
        again = true;
        continue;
      }
      // Text typed during the save waits for its own pause, unless the person is leaving.
      if (!this.leaving && !this.single && !pageWhy) return !this.dirty() && !this.unsettled();
    }
  }

  /** No two blocks of the page leave here under one key (walk.ts). */
  private apart(): void {
    const tr = keyedApart(this.o.page.state);
    if (tr) this.o.page.dispatch(tr);
  }

  private request(turnedAway: Set<keyof PageZones>): SaverUnanswered | null {
    this.apart();
    let batch = this.batch();
    if (this.single && batch.ops.length > 1) {
      // Removals go last: one sent ahead of a part that is then refused could take a moved part's only stored copy.
      const at = Math.max(0, batch.ops.findIndex((o) => o.op !== 'delete'));
      const one = batch.ops[at];
      batch = { ops: [one], of: [batch.of[at]], inserted: batch.inserted.slice(0, madeBy(one)) };
    } else if (batch.ops.length > MOST_PARTS) {
      // More than one call takes: the rest goes in the calls after it. Removals are first, so room is made before it is used.
      const ops = batch.ops.slice(0, MOST_PARTS);
      batch = { ops, of: batch.of.slice(0, MOST_PARTS), inserted: batch.inserted.slice(0, ops.reduce((sum, o) => sum + madeBy(o), 0)) };
    }
    // The header and footer go in a call of their own, after the parts, so a refusal of them sets no part aside.
    const zones = batch.ops.length ? [] : this.zonesToSend().filter((name) => !turnedAway.has(name));
    if (zones.length) batch = { ops: [{ op: 'setPage', page: Object.fromEntries((this.single ? zones.slice(0, 1) : zones).map((name) => [name, this.typed[name]])) }], of: [], inserted: [] };
    return batch.ops.length ? { batch, request: { baseRevision: this.revision, ops: batch.ops, sittingId: this.o.sittingId } } : null;
  }

  private fail(why: string): false {
    this.failure = why;
    return false;
  }

  private settle({ batch, request }: SaverUnanswered, reply: EditReply): void {
    this.updatedAt = reply.updatedAt ?? this.updatedAt;
    // What is left to fill in is the service's to count, and a save's answer is the first to hear of it.
    if (reply.toFill) this.o.onSaid?.({ toFill: reply.toFill });
    const [first] = batch.ops;
    if (first?.op === 'setPage') return this.settlePage(first.page, request.baseRevision, reply);
    const known = new Set(this.stored.map((h) => h.id));
    // `title` and `page` are no parts of the page, so they are never taken for a new one.
    const fresh = [...new Set(reply.changed)].filter((id) => !known.has(id) && id !== 'title' && id !== 'page');
    const matched = fresh.length === batch.inserted.length;
    const ids = matched ? fresh : [];
    batch.inserted.forEach(({ key }, i) => matched && this.ids.set(key, ids[i]));
    if (!matched) this.unplaced = batch.inserted;
    this.stored = applied(this.stored, batch, ids);
    // One step is this save. More, or parts the reply names as others', means somebody else saved too: theirs are taken
    // from the answer, or read before anything else is sent. Until then the revision stays, so nothing of theirs can be
    // written over. A save of ours that changed nothing takes no step, so theirs alone reads as one.
    if (!matched || reply.revision > request.baseRevision + 1 || reply.others.length) {
      if (!this.bring(reply)) this.mustRead = true;
      return;
    }
    const written = new Map(reply.pieces.map((p) => [p.id, p]));
    const asStored = this.stored.map((h) => (written.has(h.id) ? this.asSent(this.held(written.get(h.id)!)) : h));
    if (asStored.some((h, i) => h.same !== this.stored[i].same)) this.merge(asStored);
    this.stored = asStored;
    this.revision = reply.revision;
    this.version = reply.version;
  }

  private settlePage(sent: Partial<PageZones>, base: number, reply: EditReply): void {
    // What is stored now is what was sent; a zone typed in again since then stays to be sent, over that.
    this.zones = { ...this.zones!, ...sent };
    Object.assign(this.base, sent);
    this.dropStored();
    const said = saidOf(reply.pieces);
    if (said.page) {
      this.takePage(said.page);
      this.o.onSaid?.(said);
    } else this.mustRead = true;
    if (reply.revision > base + 1 || reply.others.length) {
      if (!this.bring(reply)) this.mustRead = true;
      return;
    }
    this.revision = reply.revision;
    this.version = reply.version;
  }

  private async reread(): Promise<boolean> {
    try {
      const item = await this.o.read();
      this.mustRead = false;
      this.take(item);
      this.takePage(item.page);
      this.o.onSaid?.({ title: item.title, page: item.page });
      this.mayEdit = item.mayEdit;
      return item.mayEdit || this.fail('You can no longer edit this document.');
    } catch (e) {
      return this.fail(reason(e));
    }
  }

  /** Takes the parts an answer or a refusal carries. False when they do not make up the whole document. */
  private bring(moved: Moved | undefined): boolean {
    if (moved?.revision === undefined || !moved.ids || !moved.pieces) return false;
    const pieces = wholeFrom(moved.ids, moved.pieces, this.stored.map(storedOf));
    if (!pieces) return false;
    this.take({ pieces, revision: moved.revision, version: moved.version ?? this.version });
    const said = saidOf(moved.pieces);
    this.takePage(said.page);
    if (Object.keys(said).length) this.o.onSaid?.(said);
    return true;
  }

  /**
   * A stored piece as it was last sent reads as the page's own: a cover whose title is emptied is sent with the title it
   * had (ops.ts), and the service answering with that must not type it back onto the page.
   */
  private asSent(theirs: Held): Held {
    const mine = this.stored.find((h) => h.id === theirs.id);
    return mine?.piece.kind === 'cover' && this.same(mine.piece) === theirs.same ? mine : theirs;
  }

  private take(item: Pick<WrittenItem, 'pieces' | 'revision' | 'version' | 'updatedAt'>): void {
    this.updatedAt = item.updatedAt ?? this.updatedAt;
    const remote = item.pieces.map((p) => this.asSent(this.held(p)));
    if (this.unplaced.length) {
      const known = new Set(this.stored.map((h) => h.id));
      for (const h of remote) {
        const at = known.has(h.id) ? -1 : this.unplaced.findIndex((u) => u.same === h.same);
        if (at < 0) continue;
        this.ids.set(this.unplaced[at].key, h.id);
        this.stored = [...this.stored, h];
        this.unplaced = this.unplaced.filter((_, i) => i !== at);
      }
      this.unplaced = [];
    }
    this.merge(remote);
    this.stored = remote;
    this.revision = item.revision;
    this.version = item.version;
  }

  private merge(remote: Held[]): void {
    const change = incoming(this.stored, remote, this.blocks(), this.conflicts);
    this.conflicts = change.conflicts;
    // The page tells the saver of its change at once, and is compared with the pieces it now shows.
    this.stored = remote;
    const tr = shown(this.o.page.state, change);
    if (tr.docChanged) this.o.page.dispatch(tr);
    if (change.restored) this.o.onNotice?.('Something you deleted was changed by someone else, so it is back.');
  }
}

type SaverUnanswered = { request: EditRequest; batch: Batch };
/** What a save's answer and a refusal say moved. */
type Moved = { revision?: number; version?: number; ids?: string[]; pieces?: StoredPiece[] };
