// What the ui scripts share to save an agent: every tab saves the agent's spec by PUT, naming the copy it read, and
// the fields go to their homes in the spec through the console's own mapping, so a script saves as the page does.
import { specWithFields } from '../../../apps/console/src/lib/agent-spec-fields.ts';

/** The agent's spec as `headers` reads it now, with the version and digest a save names. */
export async function agentSpec(agentsUrl, headers, id) {
  const r = await fetch(`${agentsUrl}/v1/agents/${id}/spec`, { headers });
  return r.ok ? ((await r.json().catch(() => ({}))).data ?? {}) : {};
}

/**
 * The PUT body that saves `fields` (the agent page's draft names: toolIds, brief, guardrails, limits, ...) on the
 * agent's spec as `headers` reads it now. A `note` goes with the save. Read it immediately before the save: any other
 * write to the agent (a reference, a skill, a publish) changes the digest.
 */
export async function specBody(agentsUrl, headers, id, fields) {
  const { note, ...rest } = fields;
  const view = await agentSpec(agentsUrl, headers, id);
  return { spec: specWithFields(view.spec ?? {}, rest), baseVersion: view.version, baseDigest: view.digest, ...(note ? { note } : {}) };
}

/**
 * Save `fields` on an agent as `headers`, read as `readAs` (default `headers`). Returns the fetch Response of the PUT,
 * whose data is the saved spec's view ({ spec, version, digest }). A tool or base the spec cannot name answers 422.
 */
export async function saveAgent(agentsUrl, headers, id, fields, readAs = headers) {
  const body = await specBody(agentsUrl, readAs, id, fields);
  return fetch(`${agentsUrl}/v1/agents/${id}/spec`, { method: 'PUT', headers, body: JSON.stringify(body) });
}
