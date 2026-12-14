import assert from 'node:assert/strict';
import { test } from 'node:test';

import { newProjectBody, placeRefusal, type NewProjectValues } from './risk-new-project.ts';
import { refuseBusinessLine } from './risk-business-lines.ts';
import { projectLine, subjectWords } from './risk-project-words.ts';

const base: NewProjectValues = { name: '  Returns review ', kind: 'model', subject: null, businessLine: '', residual: 'unrated', usesAi: true };

// The route refuses a subject on a kind that is not agent or workflow, and a built-here project without one.
test('a project built here sends the picked subject and takes its kind; every other kind sends none', () => {
  const built = newProjectBody('rp_a1', { ...base, kind: 'built_here', subject: { id: 'workflow:wf_9', label: 'Returns check' } });
  assert.deepEqual([built.kind, built.subject], ['workflow', { kind: 'workflow', id: 'wf_9' }]);
  const other = newProjectBody('rp_a1', { ...base, kind: 'other' });
  assert.deepEqual([other.kind, other.subject, other.name], [null, null, 'Returns review']);
  assert.deepEqual([newProjectBody('rp_a1', base).kind, newProjectBody('rp_a1', base).subject], ['model', null]);
});

test('no business line and no rating are sent as null, not as an empty string or a made-up level', () => {
  const body = newProjectBody('rp_a1', base);
  assert.deepEqual([body.businessLine, body.residual], [null, null]);
  assert.equal(newProjectBody('rp_a1', { ...base, businessLine: 'Cards', residual: 'high' }).residual, 'high');
});

// The server names the field a refusal is about; one that names none is about the whole create.
test('a refusal is shown at its field, or in the dialog when it is about the whole create', () => {
  assert.deepEqual(placeRefusal({ status: 400, message: 'businessLine: choose one of this team’s business lines.', details: { field: 'businessLine' } }), { field: 'businessLine', message: 'choose one of this team’s business lines.' });
  assert.equal(placeRefusal({ status: 409, code: 'name_taken', message: 'This team already has a risk project named Card disputes.', details: { field: 'name' } }).field, 'name');
  assert.equal(placeRefusal({ status: 409, code: 'subject_taken', message: 'Intake assistant already has a risk project, Vendor review. Open that project instead.', details: { field: 'subject' } }).field, 'subject');
  assert.equal(placeRefusal({ status: 409, message: 'A knowledge base named Risk: X already exists in this team.' }).field, 'root');
  assert.equal(placeRefusal({ status: 503, message: 'Knowledge could not be reached.' }).field, 'root');
});

test('the line under a project name has no stray separator when it has no business line', () => {
  assert.equal(projectLine({ businessLine: '', usesAi: true }), 'uses AI');
  assert.equal(projectLine({ businessLine: 'Cards', usesAi: true }), 'Cards · uses AI');
  assert.equal(projectLine({ kind: null, businessLine: null, usesAi: false }, true), 'Other');
});

test('a business line that repeats one in the list in any case, or runs past 80 characters, is refused with the reason', () => {
  assert.equal(refuseBusinessLine('consumer lending', ['Small business lending', 'Consumer lending']), 'Consumer lending is already in the list.');
  assert.equal(refuseBusinessLine('x'.repeat(81), []), 'Use 80 characters or fewer.');
  assert.equal(refuseBusinessLine('Agricultural lending', ['Consumer lending']), undefined);
});

// A slow agents service must not read as a deleted agent: only `removed` says removed.
test('a subject whose name could not be read is not called removed', () => {
  assert.equal(subjectWords({ name: null, removed: false }), 'Name could not be loaded');
  assert.equal(subjectWords({ name: null, removed: true }), 'Subject removed');
  assert.equal(subjectWords({ name: 'Discharge packet', removed: false }), 'Discharge packet');
  assert.equal(subjectWords(null), null);
});
