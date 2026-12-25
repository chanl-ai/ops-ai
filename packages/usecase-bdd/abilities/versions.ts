// The Versions tab of an agent or a skill: each step made with the routes the console calls, as the signed-in person.
// The api layer reads the version lists the tab draws; the ui layer reads the tab itself. Both set up and save the
// same way, so a ui run proves the screen shows what the list holds.
import type { Page, TestInfo } from '@playwright/test';
import { Http } from './api.ts';
import type { Persona, Target } from './target.ts';

export type Kind = 'agent' | 'skill';
export type Thing = { kind: Kind; id: string; name: string };

const route = (t: Thing) => (t.kind === 'agent' ? `/v1/agents/${t.id}` : `/v1/skills/${t.id}`);

export class Versions {
  readonly http: Http;
  constructor(protected t: Target) { this.http = new Http(t); }

  async createAgent(name: string): Promise<Thing> {
    const made = await this.http.as('James', 'POST', 'agents', '/v1/agents', { name: `${this.t.prefix} ${name}`, role: 'Answers questions' });
    return { kind: 'agent', id: made.id, name };
  }

  async createSkill(name: string): Promise<Thing> {
    const slug = `${this.t.prefix}-${name.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;
    const made = await this.http.as('James', 'POST', 'agents', '/v1/skills', {
      name: `${this.t.prefix} ${name}`, slug, useWhen: 'A person asks for a refund', instructions: 'Refund in full.', guardrails: [],
    });
    return { kind: 'skill', id: made.id, name };
  }

  /** One save as the editor makes it: the copy last read goes back with the changed fields; a null takes a field out. */
  async save(thing: Thing, fields: Record<string, unknown>, who: Persona = 'James') {
    if (thing.kind === 'skill') {
      const opened = await this.http.as(who, 'GET', 'agents', route(thing));
      return this.http.as(who, 'PUT', 'agents', `${route(thing)}/draft`, { baseVersion: opened.version, baseDigest: opened.digest, ...fields });
    }
    const opened = await this.http.as(who, 'GET', 'agents', `${route(thing)}/spec`);
    const spec = Object.fromEntries(Object.entries({ ...opened.spec, ...fields }).filter(([, v]) => v !== null));
    return this.http.as(who, 'PUT', 'agents', `${route(thing)}/spec`, { spec, baseVersion: opened.version, baseDigest: opened.digest });
  }

  /** The newest version asked to go live; the id of the request. */
  async ask(thing: Thing, note = ''): Promise<{ id: string; status: string }> {
    const body = thing.kind === 'agent' ? { version: await this.newest(thing) } : { note };
    const asked = await this.http.as('James', 'POST', 'agents', `${route(thing)}/publish-requests`, body);
    // A skill answers with its detail: the newest version names its request and says whether it is still in review.
    if (thing.kind === 'skill') {
      const newest = asked.versions[0];
      return { id: newest.reviewId, status: newest.state === 'in_review' ? 'pending' : newest.state };
    }
    return { id: asked.id, status: asked.status };
  }

  async decide(requestId: string, decision: 'approved' | 'rejected', reason = '') {
    return this.http.as('Maya', 'POST', 'agents', `/v1/publish-requests/${requestId}/decision`, { decision, ...(reason ? { reason } : {}) });
  }

  /** The newest version goes live: James asks and Maya approves, unless the stack approves at once. */
  async publish(thing: Thing) {
    const asked = await this.ask(thing);
    if (asked.status === 'pending') await this.decide(asked.id, 'approved');
  }

  async newest(thing: Thing): Promise<number> {
    const read = await this.rows(thing);
    return Math.max(...read.map((v) => v.version));
  }

  /** The versions the tab lists, newest first, each with its change list. */
  protected async rows(thing: Thing): Promise<Array<{ version: number; changes: string[] }>> {
    const got = await this.http.as('James', 'GET', 'agents', thing.kind === 'agent' ? `${route(thing)}/versions` : route(thing));
    return thing.kind === 'agent' ? got : got.versions;
  }

  /** What the Versions tab lists under one version. */
  async changes(thing: Thing, version: number): Promise<string[]> {
    const row = (await this.rows(thing)).find((v) => v.version === version);
    if (!row) throw new Error(`${thing.kind} ${thing.name} has no v${version} on its Versions tab`);
    return row.changes;
  }

  /** What the approver reads on the request. */
  async requested(requestId: string): Promise<string[]> {
    const read = await this.http.as('Maya', 'GET', 'agents', `/v1/publish-requests/${requestId}`);
    return read.agentPublish?.changes ?? [];
  }

  /** The team's publish review set to "always" for agents, as Settings > Policies does; the value to put back is returned. */
  async reviewEveryAgentPublish(): Promise<() => Promise<unknown>> {
    const path = '/v1/policies/publishReview';
    const held = ((await this.http.as('Priya', 'GET', 'platform', path).catch(() => null)) as any)?.value ?? {};
    // Only area-to-mode pairs go back: anything else the read carries is not part of the setting.
    const areas = ['agents', 'workflows', 'guardrails', 'skills', 'widgets', 'tools'], modes = ['always', 'major', 'never'];
    const before = Object.fromEntries(Object.entries(held).filter(([k, m]) => areas.includes(k) && modes.includes(m as string)));
    await this.http.as('Priya', 'PUT', 'platform', path, { value: { ...before, agents: 'always' } });
    // A policy change refreshes every token, so each person signs in again on their next step.
    this.http.forget();
    return async () => { await this.http.as('Priya', 'PUT', 'platform', path, { value: before }); this.http.forget(); };
  }

  async remove(thing: Thing) {
    if (thing.kind === 'agent') return this.http.as('James', 'DELETE', 'agents', route(thing));
    return this.http.as('James', 'POST', 'agents', `${route(thing)}/deprecate`, { reason: "A use case's own skill; it ends with the use case." });
  }
}

export class VersionsUi extends Versions {
  constructor(t: Target, private page: Page, private info: TestInfo) { super(t); }

  private signedIn = false;
  private async signIn() {
    if (this.signedIn) return;
    const { email, password } = this.t.people.Maya;
    await this.page.goto(`${this.t.console}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await this.page.getByLabel('Work email').fill(email);
    await this.page.getByLabel('Password').fill(password);
    await this.page.getByTestId('login-submit').click();
    await this.page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 })
      .catch(async (e) => { await this.shot('sign-in did not leave the login page'); throw e; });
    this.signedIn = true;
  }

  /** The tab as Maya reads it: the version picked, and the "What changed" lines under it. */
  async changes(thing: Thing, version: number): Promise<string[]> {
    await this.signIn();
    const page = this.page;
    if (thing.kind === 'agent') {
      await page.goto(`${this.t.console}/build/agents/${thing.id}/versions`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('agent-versions-view').waitFor({ timeout: 120_000 });
      await page.getByTestId(`version-row-v${version}`).getByRole('button').click();
      const lines = page.getByTestId('version-details').locator('li');
      // The details draw once the version is read; every version lists at least one line.
      await lines.first().waitFor({ timeout: 120_000 });
      await this.shot(`${thing.name}: Versions tab, v${version}`);
      return (await lines.allInnerTexts()).map((s) => s.trim());
    }
    await page.goto(`${this.t.console}/build/skills/${thing.id}?tab=versions`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('skill-versions-tab').waitFor({ timeout: 120_000 });
    // By the version's own element: a row's text runs together ("v2In review..."), so a word pattern never matches.
    const row = page.getByTestId('skill-version-row').filter({ has: page.getByText(`v${version}`, { exact: true }) }).first();
    // The tab's frame shows before its rows load; every version lists at least one line.
    await row.locator('li').first().waitFor({ timeout: 120_000 });
    await this.shot(`${thing.name}: Versions tab, v${version}`);
    return (await row.locator('li').allInnerTexts()).map((s) => s.trim());
  }

  /** The approver's page for the request is opened and shot as evidence; the lines judged are read from the request
   *  through the api, so this layer proves the page opens for Maya, not what its text says. */
  async requested(requestId: string): Promise<string[]> {
    await this.signIn();
    await this.page.goto(`${this.t.console}/work/tasks?review=${requestId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await this.page.waitForTimeout(2000);
    await this.shot('the request as Maya opens it');
    return super.requested(requestId);
  }

  private async shot(name: string) {
    await this.info.attach(name, { body: await this.page.screenshot({ fullPage: false }), contentType: 'image/png' });
  }
}
