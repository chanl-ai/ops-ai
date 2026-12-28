// Names the route a setup or demo script called, as the route's OpenAPI document writes it, for its messages. The same
// rule as scripts/route_name.py; scripts/tests/test_route_name.py runs both on the same addresses.

// The console's page of an invitation, and the platform's routes under one.
const INVITATION = /(?<=\/)(invites?)\/([^/?#\s"']+)/g;
const TOKEN = '{token}';

/** The path of `address` with an invitation written `{token}`; its host and its query are left out. */
export function route(address) {
  const path = address.replace(/^[a-z][a-z0-9+.-]*:\/\/[^/?#]*/, '').split(/[?#]/)[0];
  return path.replace(INVITATION, `$1/${TOKEN}`);
}

/** What a refused fetch says: its route, the status and the start of the reply's body, worded the same way. */
export function refusal(r, body, limit = 300) {
  let said = JSON.stringify(body);
  for (const [, , token] of r.url.matchAll(INVITATION)) said = said.replaceAll(token, TOKEN);
  return `${route(r.url)} answered ${r.status}: ${said.slice(0, limit)}`;
}
