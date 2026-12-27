// A risk project's evidence file through the generated operation, against a fake fetch: the file must come back as
// the object the server sent, with its four parts and counts, and a refusal as its typed error. The use-case runner
// runs no TypeScript SDK script, so this is the TypeScript half of uc-1005's SDK layer.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { Forbidden, OpsAI } from '../dist/index.js';

const client = (handler) =>
  new OpsAI({ apiKey: 'ok_test', baseUrl: 'https://ops.test', team: 'team_a', fetch: async (url, init) => handler(new URL(url), init ?? {}) });

const file = {
  generatedAt: '2026-12-18T10:00:00Z',
  requestedBy: 'usr_admin',
  counts: { auditEntries: 2, documents: 1 },
  project: { id: 'rp_claims', name: 'Claims triage model' },
  documents: [{ id: 'doc_1', name: 'Model card.pdf' }],
  documentsNotice: null,
  assessment: { id: 'ra_1', riskLevel: 'medium', projectLevel: 'medium' },
  auditEntries: [{ action: 'risk_project.assessed' }, { action: 'risk_project.created' }],
};

test("an admin downloads a project's evidence and reads its four parts", async () => {
  let seen;
  const got = await client((url) => {
    seen = url;
    return new Response(JSON.stringify(file), {
      status: 200,
      headers: {
        'content-type': 'application/json',
        'content-disposition': 'attachment; filename="rp_claims-evidence-2026-12-18.json"',
      },
    });
  }).raw.platform.risk_project_evidence({ path: { project_id: 'rp_claims' } });
  assert.equal(seen.pathname, '/api/platform/v1/risk/projects/rp_claims/evidence');
  assert.equal(got.project.name, 'Claims triage model');
  assert.equal(got.documents.length, got.counts.documents);
  assert.equal(got.assessment.riskLevel, 'medium');
  assert.equal(got.auditEntries.length, got.counts.auditEntries);
});

test('a member without audit view gets admin_required as a typed refusal', async () => {
  const body = { success: false, error: { code: 'admin_required', message: 'Only an admin may do this.', requestId: 'req_7' } };
  await assert.rejects(
    client(() => new Response(JSON.stringify(body), { status: 403 })).raw.platform.risk_project_evidence({ path: { project_id: 'rp_claims' } }),
    (e) => e instanceof Forbidden && e.code === 'admin_required' && e.requestId === 'req_7',
  );
});
