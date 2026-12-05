/**
 * Readers for the thread stream's frames (`POST /v1/threads/{id}/runs/stream`), typed by the generated schemas.
 *
 * Each Server-Sent Event carries one `{event, runId, seq, node?, data?}` envelope. `readFrame` returns the plan, mode
 * and hand-over envelopes as their generated types and every other event as an `UnknownFrame`, so a reader built
 * before the server added an event keeps reading the stream instead of throwing.
 */
import type { components } from './generated/agents.js';

export type PlanFrame = components['schemas']['PlanFrame'];
export type ModeFrame = components['schemas']['ModeFrame'];
export type HandoffFrame = components['schemas']['HandoffFrame'];

/** An event this SDK has no type for: its name, sequence number and the envelope as sent. */
export interface UnknownFrame {
  kind: 'unknown';
  event: string;
  seq: number | undefined;
  raw: Record<string, unknown>;
}

export type Frame = PlanFrame | ModeFrame | HandoffFrame | UnknownFrame;

const TYPED = new Set(['plan', 'mode', 'handoff']);

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);

/** The envelope of one streamed item: the transport yields `{event, data}` with the envelope as `data`. */
function envelope(item: unknown): Obj {
  if (isObj(item)) {
    const inner = item.data;
    if (isObj(inner) && 'seq' in inner && 'event' in inner) return inner;
    return item;
  }
  return { event: '', data: item };
}

/** One streamed item as its typed frame, or an `UnknownFrame` for any event without a type here. */
export function readFrame(item: unknown): Frame {
  const env = envelope(item);
  const event = String(env.event ?? '');
  if (TYPED.has(event) && isObj(env.data)) return env as unknown as Frame;
  return { kind: 'unknown', event, seq: typeof env.seq === 'number' ? env.seq : undefined, raw: env };
}

export async function* readFrames(items: AsyncIterable<unknown> | Iterable<unknown>): AsyncGenerator<Frame> {
  for await (const item of items) yield readFrame(item);
}
