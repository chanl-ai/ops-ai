/** Two sample templates for a console with no service behind it, in the shapes the template routes answer. */
import { seedDocuments } from './seed';
import type { ListParams } from '@/lib/types/query';
import type { ComposedDocument, StoredPiece, Template, WrittenRecord } from '@/lib/types/written';

import type { WrittenApi } from '../../written-contract';

const NOTE = 'This text is a starting point. Read every sentence and have the terms checked before you send it. Then delete this note.';
const note: StoredPiece = { id: 'note', kind: 'text', attrs: { style: 'callout', align: null }, text: NOTE };
const br = (id: string): StoredPiece => ({ id, kind: 'pageBreak' });
const need = (name: string, label: string, required = true) => ({ name, label, type: 'text', required, hint: null, dateOrder: null, options: null });

const TEMPLATES: Template[] = [
  {
    id: 'tpl_loan-proposal',
    version: 1,
    kind: 'document',
    name: 'Loan proposal',
    description: 'An offer to a business: terms, costs, repayment and signatures.',
    needs: [need('client', 'Borrower'), need('amount', 'Loan amount'), need('project', 'Project'), need('lender', 'Lender')],
    options: [
      { id: 'history', label: 'Your business today', hint: null, on: true },
      { id: 'security', label: 'Security', hint: 'Left out, the proposal says nothing about security', on: false },
    ],
    theme: null,
    pieces: [
      { id: 'cover', kind: 'cover', title: 'Loan proposal', subtitle: '{client}' },
      note,
      br('b1'),
      { id: 'h-offer', kind: 'heading', level: 1, text: 'Our offer at a glance' },
      { id: 'offer', kind: 'text', text: '{lender} offers {client} a loan of {amount} for {project}.' },
      { id: 'secured', kind: 'text', text: '[What secures the loan]', toConfirm: ['[What secures the loan]'], option: 'security' },
      { id: 'b2', kind: 'pageBreak', option: 'history' },
      { id: 'h-today', kind: 'heading', level: 1, text: 'Your business today', option: 'history' },
      { id: 'today', kind: 'text', text: 'The table shows sales, costs and money left for each year.', option: 'history' },
      br('b3'),
      { id: 'h-next', kind: 'heading', level: 1, text: 'Conditions and next steps' },
      { id: 'next', kind: 'text', text: 'This proposal is not a commitment to lend.' },
    ],
  },
  {
    id: 'tpl_monthly-report',
    version: 1,
    kind: 'document',
    name: 'Monthly report',
    description: 'Summary, figures, one chart, what changed and what comes next.',
    needs: [need('team', 'Team'), need('month', 'Month')],
    options: [],
    theme: null,
    pieces: [
      note,
      { id: 'h-report', kind: 'heading', level: 1, text: 'Monthly report' },
      { id: 'when', kind: 'text', text: '{team}, {month}' },
      { id: 'summary', kind: 'text', text: '[Say in three sentences how the month went]', toConfirm: ['[Say in three sentences how the month went]'] },
    ],
  },
];

const MAY = { ok: true, code: null, reason: null };

const labels = (t: Template) => Object.fromEntries(t.needs.map((n) => [n.name, n.label]));

export function createTemplatesMock({ refusal, later }: { refusal: (message: string, status: number, code: string, details?: Record<string, unknown>) => Error; later: <T>(value: T) => Promise<T> }): Pick<WrittenApi, 'listTemplates' | 'template' | 'composeTemplate' | 'saveAsTemplate' | 'changeTemplate' | 'deleteTemplate'> {
  const held = [...TEMPLATES];
  const find = (id: string) => {
    const found = held.find((t) => t.id === id);
    if (!found) throw refusal('Not found', 404, 'not_found');
    return found;
  };
  const now = ({ id, version, kind, name }: Template) => ({ id, version, kind, name });
  /** The template at the version last read. */
  const over = (id: string, version: number) => {
    const found = find(id);
    if (found.version !== version) throw refusal('This template changed.', 409, 'template_changed', now(found));
    return found;
  };
  const free = (name: string, but?: string) => {
    const other = held.find((t) => t.id !== but && t.name.toLowerCase() === name.toLowerCase());
    if (other) throw refusal('A template of this name exists.', 409, 'name_taken', now(other));
  };
  const put = (next: Template) => {
    held[held.findIndex((t) => t.id === next.id)] = next;
    return later(now(next));
  };
  return {
    listTemplates: async ({ page, pageSize, search }: ListParams) => {
      const words = (search ?? '').trim().toLowerCase();
      const all = held.filter((t) => `${t.name} ${t.description}`.toLowerCase().includes(words)).sort((a, b) => a.name.localeCompare(b.name));
      const data = all.slice((page - 1) * pageSize, page * pageSize).map((t) => ({ id: t.id, version: t.version, kind: t.kind, name: t.name, description: t.description, preview: t.pieces.filter((p) => p.id !== 'note').slice(0, 3), fieldLabels: labels(t), theme: t.theme, updatedAt: new Date().toISOString(), can: { edit: MAY, delete: MAY } }));
      const totalPages = Math.max(1, Math.ceil(all.length / pageSize));
      return later({ data, pagination: { page, pageSize, total: all.length, totalPages, hasNext: page < totalPages, hasPrev: page > 1, nextCursor: null }, facets: {}, can: { create: MAY } });
    },
    // The sheets are drawn from the page settings, which a template answers with.
    template: async (id) => later({ ...find(id), page: seedDocuments()[0]!.page }),
    saveAsTemplate: async (_id, { name, description, replaces }) => {
      const old = replaces && over(replaces.id, replaces.baseVersion);
      free(name, old?.id);
      if (old) return put({ ...TEMPLATES[1]!, id: old.id, version: old.version + 1, name, description: description ?? old.description });
      const saved = { ...TEMPLATES[1]!, id: `tpl_sample_${held.length + 1}`, name, description: description ?? '' };
      held.push(saved);
      return later(now(saved));
    },
    changeTemplate: async (id, { baseVersion, name, description }) => {
      const old = over(id, baseVersion);
      if (name) free(name, id);
      return put({ ...old, version: old.version + 1, name: name ?? old.name, description: description ?? old.description });
    },
    deleteTemplate: async (id, version) => {
      held.splice(held.indexOf(over(id, version)), 1);
      return later({ id });
    },
    composeTemplate: async (id, { version, title, options }) => {
      const t = find(id);
      if (version !== t.version) throw refusal('This template changed.', 409, 'template_changed');
      const pieces = t.pieces.filter((p) => !p.option || options?.includes(p.option)).map(({ id: _key, option: _option, ...piece }) => piece);
      const ops = t.needs.map((n) => ({ op: 'setField', name: n.name, label: n.label, type: n.type, required: n.required, value: '' }));
      return later({ kind: t.kind, title: title || t.name, typeId: t.id, typeVersion: t.version, pieces, ops });
    },
  };
}

/** The sample document a composed body makes: its parts numbered, its facts empty, its note named. */
export function composedRecord(id: string, body: ComposedDocument): WrittenRecord {
  const pieces = body.pieces.map((piece, i) => ({ ...piece, id: `p${i + 1}` }) as StoredPiece);
  const fields = (body.ops as { op: string; name: string; label: string; required: boolean }[]).filter((o) => o.op === 'setField');
  const noted = pieces.filter((p) => p.kind === 'text' && p.text === NOTE).map((p) => p.id);
  return {
    ...seedDocuments()[0]!,
    id,
    kind: body.kind,
    title: body.title,
    revision: 1,
    version: 1,
    pieces,
    updatedAt: new Date().toISOString(),
    fieldInfo: Object.fromEntries(fields.map((f) => [f.name, { label: f.label, required: f.required, missing: true }])) as WrittenRecord['fieldInfo'],
    toFill: { count: noted.length, items: noted.length ? [{ kind: 'note', pieceIds: noted }] : [] },
  } as WrittenRecord;
}
