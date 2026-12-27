/**
 * Sends every call this process makes to a server on this machine on a connection of its own. A script that blocks node
 * (execFileSync) delays the timer that drops node's idle connections past the 5 seconds uvicorn keeps one open, so the
 * next call would go out on a connection the service has closed and fail with "other side closed". Nothing is sent
 * again: a service that is down still fails the call. Returns the undo.
 */
export function ownConnectionPerCall(): () => void {
  const original = globalThis.fetch;
  globalThis.fetch = (input: string | URL | Request, init?: RequestInit) => {
    const { hostname } = new URL(input instanceof Request ? input.url : String(input));
    if (hostname !== '127.0.0.1' && hostname !== 'localhost') return original(input, init);
    const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
    headers.set('Connection', 'close');
    return original(input, { ...init, headers });
  };
  return () => {
    globalThis.fetch = original;
  };
}
