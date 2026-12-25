// The api layer: each step made with the routes the console and SDKs call, as the signed-in person.
import { readFileSync } from 'node:fs';
import { type Target, type Run, type Facts, type Layer, type Persona, type Service, notice, python } from './target.ts';

export class Http {
  private tokens = new Map<Persona, string>();
  constructor(private t: Target) {}

  /** Drops every held sign-in, for a step that changes what a token carries. */
  forget() { this.tokens.clear(); }

  async signIn(who: Persona) {
    const { email, password } = this.t.people[who];
    const r = await fetch(`${this.t.services.platform}/v1/auth/sign-in`, {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ email, password }),
    });
    const session = unwrap(await read(r));
    this.tokens.set(who, session.token);
    return session;
  }

  async as(who: Persona, method: string, service: Service, path: string, body?: unknown, raw?: Buffer, rawType = 'application/octet-stream') {
    if (!this.tokens.has(who)) await this.signIn(who);
    const res = await fetch(`${this.t.services[service]}${path}`, {
      method,
      headers: {
        authorization: `Bearer ${this.tokens.get(who)}`, 'x-team-id': this.t.people[who].team,
        'content-type': raw ? rawType : 'application/json',
      },
      body: raw ? new Uint8Array(raw) : (body === undefined ? undefined : JSON.stringify(body)),
    });
    return unwrap(await read(res));
  }
}

async function read(res: Response) {
  const text = await res.text();
  const json = text ? JSON.parse(text) : {};
  if (!res.ok) throw new Error(`${res.status} ${json.error?.code ?? ''}: ${json.error?.message ?? text.slice(0, 200)}`);
  return json;
}
// A list answer is an array, or an object holding it under one of these keys.
export const rows = (j: any): any[] => {
  if (Array.isArray(j)) return j;
  for (const k of ['items', 'data', 'results', 'cards', 'bases']) if (j && k in j) return rows(j[k]);
  return [];
};
const unwrap = (j: any) => (j && typeof j === 'object' && 'data' in j && !('id' in j) ? j.data : j);

export class Api implements Layer {
  readonly http: Http;
  constructor(private t: Target) { this.http = new Http(t); }
  get target() { return this.t; }

  async publishCopy() {
    const h = this.http, james = 'James', p = this.t.prefix;
    const typeId = `${p}_legal_notice`, workflowId = `${p}_mail_document`;
    const seeded = python('seed_type', { name: 'LEGAL_NOTICE' });
    await h.as(james, 'POST', 'documents', '/v1/document-types', { ...seeded, id: typeId, name: `${p} Legal notice` });
    const source = (await h.as(james, 'GET', 'agents', '/v1/workflows/definitions/mail_document')).definition;
    await h.as('James', 'POST', 'agents', '/v1/workflows/definitions', { definition: checkedCopy(source, workflowId, typeId) });
    await h.as(james, 'POST', 'agents', `/v1/workflows/definitions/${workflowId}/publish-requests`, { note: '' });
    const stage = (await h.as(james, 'GET', 'agents', `/v1/workflows/definitions/${workflowId}`)).stage;
    return { workflowId, typeId, stage };
  }

  async sendNotice(workflowId: string): Promise<Run> {
    const h = this.http, james = 'James', name = `${this.t.prefix} levy notice.pdf`;
    const fileId = await this.upload(james, name, readFileSync(notice), 'application/pdf');
    const started = await h.as(james, 'POST', 'agents', '/v1/runs',
      { workflowId, input: { fileId, name, from: 'registry@court.example' } });
    const run = await this.until(started.runId, (r) => r.status !== 'running' && r.status !== 'queued');
    const read = run.steps.map((s: any) => s.output).find((o: any) => o?.records);
    return { runId: started.runId, status: run.status, fileId, extractionId: read?.extractionId };
  }

  /** A person's upload as the Files page makes it: a ticket, the bytes, then complete. */
  async upload(who: Persona, name: string, bytes: Buffer, mime: string): Promise<string> {
    const up = await this.http.as(who, 'POST', 'files', '/v1/files/uploads', { name, size: bytes.length, mime, purpose: 'case_attachment' });
    const fileId = up.fileId ?? up.id;
    await this.http.as(who, 'PUT', 'files', `/v1/files/uploads/${fileId}/content`, undefined, bytes, mime);
    await this.http.as(who, 'POST', 'files', `/v1/files/uploads/${fileId}/complete`, {});
    return fileId;
  }

  /** The records come from the review, which shows the person deciding it the real values, as its screen does; the
   *  extraction's own read masks personal data, and a mask cannot be typed back. */
  async correctAndApprove(run: Run, field: string, value: string) {
    const { read } = await this.http.as('Maya', 'GET', 'agents', `/reviews/${run.runId}`);
    const edited = read.records.map((r: any, i: number) => ({ values: { ...r.values, ...(i === 0 ? { [field]: value } : {}) } }));
    const decided = await this.http.as('Maya', 'POST', 'agents', `/reviews/${run.runId}/decision`,
      { decision: 'approve', inputs: { edited } });
    return { decided: decided.status, edited: edited[0].values };
  }

  async facts(run: Run, settle = false): Promise<Facts> {
    const h = this.http, maya = 'Maya';
    const got = settle ? await this.until(run.runId, (r) => !['waiting', 'running', 'queued'].includes(r.status))
      : await h.as(maya, 'GET', 'agents', `/v1/runs/${run.runId}`);
    const read = await h.as(maya, 'GET', 'documents', `/v1/documents/extractions/${run.extractionId}`);
    const opened = got.steps.map((s: any) => s.output).find((o: any) => o?.runs) ?? { runs: [] };
    const cases = [];
    for (const r of opened.runs) cases.push({ ...(await h.as(maya, 'GET', 'agents', `/v1/runs/${r.runId}`)).input?.record, runId: r.runId });
    return {
      run: got.status, outcome: got.outcome, values: read.records[0].values, corrections: read.corrections ?? [], cases,
      errors: got.steps.map((s: any) => s.output).filter((o: any) => o && typeof o === 'object' && 'error' in o),
    };
  }

  async teardown(ids: { runIds: string[]; workflowIds?: string[]; fileIds?: string[]; typeId?: string }) {
    return python('teardown', { ...this.t, ...ids });
  }

  async until(runId: string, done: (r: any) => boolean) {
    for (let i = 0; i < 90; i++) {
      const r = await this.http.as('James', 'GET', 'agents', `/v1/runs/${runId}`);
      if (done(r)) return r;
      await new Promise((ok) => setTimeout(ok, 1000));
    }
    throw new Error(`run ${runId} did not settle in 90 s`);
  }
}

// The same cut as the sdk layer's checked_copy: read, a person checks every read, save the typed values, open cases.
export function checkedCopy(source: any, workflowId: string, typeId: string) {
  const keep = new Set(['start', 'read', 'save_for_check', 'check', 'save_typed', 'open', 'manual', 'not_opened']);
  const nodes = structuredClone(source.nodes.filter((n: any) => keep.has(n.id)));
  for (const n of nodes) {
    if (n.id === 'start') delete n.parameters.onlyFromWorkflows;
    if (n.id === 'read') n.parameters.documentType = { id: typeId, version: 1 };
  }
  nodes.push({ id: 'done', type: 'ops.flow.end', typeVersion: 1, name: 'Cases opened', parameters: { outcome: 'cases_opened' } });
  const connections = source.connections
    .filter((c: any) => keep.has(c.from.node) && keep.has(c.to.node) && !(c.from.node === 'read' && c.from.port === 'ok'))
    .concat([
      { from: { node: 'read', port: 'ok' }, to: { node: 'save_for_check', port: 'in' } },
      { from: { node: 'open', port: 'started' }, to: { node: 'done', port: 'in' } },
    ]);
  return { schemaVersion: 2, id: workflowId, name: `${workflowId} mailed document, always checked`,
    description: "A use case's own copy; removed when the use case ends.", nodes, connections };
}
