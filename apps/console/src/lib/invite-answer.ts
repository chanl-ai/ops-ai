// What an invite asked for in chat answers (tools-service mcp_tools `_invited`), as the lines its card and its opened
// step show. Relative imports: the tests run under `node --test`, which does not resolve the `@/` alias.
import { plural } from './format.ts';
import { MASK_WORDS } from './masked-values.ts';

interface Invitee {
  email?: string;
  memberId?: string;
}

export interface InviteAnswer {
  role: string;
  invited: Invitee[];
  notInvited: (Invitee & { reason: string })[];
  link?: string;
}

const isPerson = (p: unknown): p is Invitee => typeof p === 'object' && p !== null;

/** The Workspace app's tool that invites (tools-service modules/seed.py). */
const INVITE = 'invite_people';
const titled = (role: string) => role.charAt(0).toUpperCase() + role.slice(1);

/** An invite's answer, or null for any other call. A person given as a text alone is their address with no id. */
export function inviteAnswer(call: { name: string; status: string; output?: unknown }): InviteAnswer | null {
  if (call.name !== INVITE || call.status !== 'success' || typeof call.output !== 'object' || call.output === null) return null;
  const o = call.output as Partial<InviteAnswer>;
  if (typeof o.role !== 'string' || !Array.isArray(o.invited) || !Array.isArray(o.notInvited)) return null;
  const invited = o.invited.map((p: unknown) => (typeof p === 'string' ? { email: p } : p));
  if (!invited.every(isPerson) || !o.notInvited.every((p) => isPerson(p) && typeof p.reason === 'string')) return null;
  return { role: titled(o.role), invited, notInvited: o.notInvited, link: o.link };
}

/** The member ids whose addresses this reader looks up in the team's people: the asker's own invite only, so any other
 * reader asks for none. */
export const invitees = (a: InviteAnswer, asker: boolean) => (asker ? [...a.invited, ...a.notInvited].flatMap((p) => (p.memberId ? [p.memberId] : [])) : []);

// A reason is a sentence's end ("is already a member"); one that is a bare code says what is certain instead.
const why = (reason: string) => (reason.includes(' ') ? reason : 'was not invited');
const HIDDEN_EMAIL = `(${MASK_WORDS['[email]']} hidden)`;

/** The answer as labelled lines. `addresses` are those the reader read, by member id; a person not in it reads as hidden. */
export function inviteFields(a: InviteAnswer, addresses: ReadonlyMap<string, string>): { label: string; value: string }[] {
  const named = (p: Invitee) => addresses.get(p.memberId ?? '') ?? (p.email && !Object.hasOwn(MASK_WORDS, p.email) ? p.email : undefined);
  const who = (p: Invitee) => named(p) ?? HIDDEN_EMAIL;
  const invited = a.invited.some(named) ? a.invited.map(who).join(', ') : `${plural(a.invited.length, 'person', 'people')} ${a.invited.length === 1 ? HIDDEN_EMAIL : '(emails hidden)'}`;
  return [
    { label: 'Role', value: a.role },
    { label: 'Invited', value: a.invited.length ? invited : 'Nobody' },
    ...(a.notInvited.length ? [{ label: 'Not invited', value: a.notInvited.map((p) => `${who(p)} ${why(p.reason)}`).join('; ') }] : []),
    ...(a.link ? [{ label: 'Link', value: a.link }] : []),
  ];
}
