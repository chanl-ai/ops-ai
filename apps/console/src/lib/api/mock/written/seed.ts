import type { StoredPiece, WrittenRecord } from '@/lib/types/written';

const yes = { ok: true, code: null, reason: null };
const can = { edit: yes, ask: yes, rename: yes, restore: yes, download: yes, delete: yes, saveAsTemplate: yes };
const page = {
  size: 'A4',
  orientation: 'portrait',
  margins: { top: 20, right: 20, bottom: 20, left: 20 },
  header: { left: [], center: [], right: [] },
  footer: { left: [], center: [], right: [[{ kind: 'text', text: 'Page ' }, { kind: 'field', field: 'pageNumber' }, { kind: 'text', text: ' of ' }, { kind: 'field', field: 'pageCount' }]] },
  firstHeader: null,
  firstFooter: null,
  differentFirstPage: false,
} satisfies WrittenRecord['page'];
const pageChoices: WrittenRecord['pageChoices'] = { sizes: ['A4', 'Letter', 'Legal'], orientations: ['portrait', 'landscape'], margins: { min: 5, max: 50 }, textMax: 200, defaults: page };

function document(id: string, title: string, version: number, updatedAt: string, pieces: StoredPiece[]): WrittenRecord {
  return { id, kind: 'document', title, revision: version, version, threadId: null, latestThreadId: null, updatedAt, removeAfter: null, restoreDays: 30, mayEdit: true, can, page, pageChoices, pieces, outline: null, sources: [], fields: {}, fieldInfo: {}, theme: null, toFill: { count: 0, items: [] } };
}

export function seedDocuments(): WrittenRecord[] {
  return [
    document('fil_sample_visit', 'Home visit plan', 4, '2026-12-22T15:10:00Z', [
      { id: 'p1', kind: 'heading', level: 1, text: 'Home visit plan' },
      { id: 'p2', kind: 'text', text: 'Weekly visits for patients who cannot travel to the clinic.' },
      { id: 'p3', kind: 'list', ordered: false, items: ['Check medication', 'Record blood pressure', 'Book the next visit'] },
    ]),
    document('fil_sample_supplier', 'Supplier review, spring', 2, '2026-12-19T09:30:00Z', [
      { id: 'p1', kind: 'heading', level: 1, text: 'Supplier review' },
      { id: 'p2', kind: 'table', columns: ['Supplier', 'On time', 'Returns'], rows: [['Northline', '96%', '1.2%'], ['Ardent', '89%', '3.4%']] },
    ]),
    document('fil_sample_course', 'Course outline: forklift safety', 1, '2026-12-12T11:00:00Z', [
      { id: 'p1', kind: 'heading', level: 1, text: 'Forklift safety' },
      { id: 'p2', kind: 'text', text: 'Four sessions of one hour, with a practical check at the end.' },
    ]),
  ];
}
