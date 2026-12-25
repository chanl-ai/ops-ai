/**
 * How a team's system writes one item into a push source: the source's address and a request to copy. The key and
 * the team are placeholders the caller fills from its own environment; the body's fields are the ones the route takes (`name`
 * identifies the item, so sending it again writes its next version).
 */
export function pushSample(base: string, sourceId: string): { address: string; curl: string } {
  const address = `${base.replace(/\/$/, '')}/sources/${sourceId}/items`;
  const body = JSON.stringify({ name: 'rates-2027', title: 'Rates 2027', text: 'The savings rate is 3.1 percent.' });
  return { address, curl: [`curl -X POST ${address} \\`, '  -H "Authorization: Bearer $OPS_API_KEY" \\', '  -H "X-Team-Id: $OPS_TEAM" \\', '  -H "Content-Type: application/json" \\', `  -d '${body}'`].join('\n') };
}

/**
 * The knowledge service's public address, ending in /v1, from the two addresses the console may be given: the
 * knowledge service's own root (the client adds /v1 to it) or the one address every area shares, which ends in /v1.
 */
export function knowledgeAddress(knowledgeUrl: string | undefined, baseUrl: string | undefined): string {
  const trim = (u: string) => u.replace(/\/$/, '');
  return knowledgeUrl ? `${trim(knowledgeUrl)}/v1` : trim(baseUrl ?? 'https://ops.example.com/v1');
}
