/** What an address of the install may hold, and what an error may say about it. The rule is `_holds_login` in
 * sdk/python/src/ops_ai/_config.py: change them together. */
import { LoginInAddress, OpsError } from './errors.js';

/** The scheme and the part up to the path, split by hand: `URL` quotes what it cannot read. */
const SPLIT = /^(?:([a-z][a-z\d+.-]*):)?(?:\/\/([^/?#]*))?/i;

/** What stands between brackets: an IPv6 address, whose zone (`%eth0`) `URL` does not read. */
function isBracketed(host: string): boolean {
  try {
    return Boolean(new URL(`http://[${host.replace(/%[^%]+$/, '')}]`));
  } catch {
    return false;
  }
}

function canBeRead(place: string): boolean {
  // A character that a host is read with as one of these, such as a wide @, hides where the login ends.
  const text = place.replace(/[@:#?]/g, '');
  const read = text.normalize('NFKC');
  if (read !== text && /[/?#@:]/.test(read)) return false;
  const host = place.slice(place.lastIndexOf('@') + 1);
  if (/[[\]]/.test(place)) {
    const [, inside, port = ''] = /^\[([^[\]]*)\](?::(.*))?$/.exec(host) ?? [];
    return inside !== undefined && isBracketed(inside) && isPort(port);
  }
  return isPort(host.includes(':') ? host.slice(host.indexOf(':') + 1) : '');
}

const isPort = (port: string) => /^\d*$/.test(port) && Number(port) <= 65535;

function holdsLogin(address: string): boolean {
  const text = address.replace(/^[\0- ]+/, '').replace(/[\t\r\n]/g, '');
  const [, scheme = '', place = ''] = SPLIT.exec(text) ?? [];
  // What cannot be read may be a password: one without its @ stands where the port does.
  if (!canBeRead(place)) return true;
  if (/^https?$/i.test(scheme) && place) return !['', ':'].includes(place.slice(0, Math.max(0, place.lastIndexOf('@'))));
  // No web address: what stands before an @ may be a password.
  return address.includes('@');
}

/** Throws `LoginInAddress` when one of them holds a user name or a password, which every request and log would carry
 * beside the key, or cannot be read. */
export function refuseLoginIn(...addresses: (string | null | undefined)[]): void {
  if (addresses.some((address) => address && holdsLogin(address))) throw new LoginInAddress();
}

/** Runs `work`, a call to `url`, and keeps the address out of the error it throws: one that names it, or that may in its
 * cause, is replaced by one that holds only the cause's code, which says what went wrong. */
export async function withoutAddress<T>(url: string, work: () => Promise<T>): Promise<T> {
  try {
    return await work();
  } catch (e) {
    throw namesAddress(e, url) ? failed(e as Error) : e;
  }
}

function namesAddress(e: unknown, url: string): boolean {
  // An `OpsError` is the API's own words.
  if (!(e instanceof Error) || e instanceof OpsError) return false;
  if (e.name === 'TypeError' && e.cause !== undefined) return true;
  const [origin, , place] = SPLIT.exec(url) ?? [];
  const text = `${e.message} ${e.cause instanceof Error ? e.cause.message : ''}`.toLowerCase();
  // The host alone does not count: it can be a word of the caller's own, such as `api`.
  return text.includes(url.toLowerCase()) || Boolean(origin && place && text.includes(origin.toLowerCase()));
}

function failed(e: Error): Error {
  const code = (e.cause as { code?: unknown } | undefined)?.code ?? (e as { code?: unknown }).code;
  return new TypeError('fetch failed', typeof code === 'string' ? { cause: { code } } : undefined);
}
