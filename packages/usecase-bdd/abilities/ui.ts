// The ui layer: the person's own action is made in the console as that person. Setup and the read-backs go through
// the api layer, so a ui run proves the screen sends what the person typed and the same questions judge it.
import type { Page, TestInfo } from '@playwright/test';
import { Api } from './api.ts';
import type { Persona, Run, Target } from './target.ts';

export class Ui extends Api {
  constructor(t: Target, private page: Page, private info: TestInfo) { super(t); }

  async signInAt(who: Persona) {
    const { email, password } = this.target.people[who];
    await this.page.goto(`${this.target.console}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await this.page.getByLabel('Work email').fill(email);
    await this.page.getByLabel('Password').fill(password);
    await this.page.getByTestId('login-submit').click();
    await this.page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  }

  async correctAndApprove(run: Run, field: string, value: string) {
    const page = this.page;
    await this.signInAt('Maya');
    await page.goto(`${this.target.console}/reviews?review=${run.runId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('document-read').waitFor({ timeout: 120_000 });
    await this.shot('the check as Maya opens it');
    await page.getByTestId(`read-input-0-${field}`).fill(value);
    await this.shot(`Maya has typed ${value} over the ${field}`);
    await page.getByTestId('option-approve').click();
    const sent = page.waitForResponse((r) => r.url().includes('/reviews/') && r.url().endsWith('/decision'), { timeout: 60_000 });
    await page.getByTestId('decide').click();
    const answer = await sent;
    const edited = (answer.request().postDataJSON()?.inputs?.edited ?? [])[0]?.values ?? {};
    await this.shot('after Approve');
    return { decided: String(answer.status()), edited };
  }

  async shotPage(path: string, name: string) {
    await this.page.goto(`${this.target.console}${path}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await this.page.waitForTimeout(1500);
    await this.shot(name);
  }

  get browser() { return this.page; }

  async showRun(run: Run) {
    await this.page.goto(`${this.target.console}/workflows/runs/${run.runId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await this.page.waitForTimeout(1500);
    await this.shot('the run page after the check');
  }

  async shot(name: string) {
    await this.info.attach(name, { body: await this.page.screenshot({ fullPage: false }), contentType: 'image/png' });
  }
}
