// A reply's parts and calls as a streamed one arrives: one whose id the reply already holds is redrawn in place (the
// plan, which each plan call sends again; a waiting call, told again with its run), any other is added after the rest.
import type { MessagePart } from './types/widgets';

export function withPart<T extends { id: string } = MessagePart>(parts: T[] | undefined, part: T): T[] {
  const held = parts ?? [];
  const at = held.findIndex((p) => p.id === part.id);
  return at < 0 ? [...held, part] : held.map((p, i) => (i === at ? part : p));
}
