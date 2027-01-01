// Shaped tool results as widget kinds: agents-service shapes a tool's output as rows, a series, a record, a
// metric, a form, a decision or steps, the registry picks how to draw it, and this turns that choice into the kind the
// one renderer set draws. Relative imports: the tests run under `node --test`, which does not resolve the `@/` alias.
import type { ChartNode, Decision, FormSpec, KindNode, MetricNode, Steps, StepStateKind, TableNode, WidgetHint } from '../types/widgets';
import { seriesToRows } from './convert.ts';
import { columnLabel, dateCell, inWords, isIsoDate, shownLabel } from './table-columns.ts';
import type { Resolved } from '../../components/chat/widget-registry.ts';

export type DrawnNode = MetricNode | TableNode | ChartNode | KindNode;

const STEP: Record<Steps[number]['state'], StepStateKind> = { pending: 'pending', running: 'active', waiting: 'waiting', done: 'done', failed: 'failed' };

function formKind(spec: FormSpec, title?: string): DrawnNode {
  const required = new Set(spec.schema.required ?? []);
  return {
    type: 'form',
    ...(title ? { title } : {}),
    fields: Object.entries(spec.schema.properties).map(([name, p]) => ({
      name,
      label: shownLabel(name, p.title),
      type: p.enum ? 'select' : p.type === 'boolean' ? 'boolean' : p.type === 'string' ? 'text' : 'number',
      ...(p.enum ? { options: p.enum.map(String) } : {}),
      ...(required.has(name) ? { required: true } : {}),
      ...(p.description ? { placeholder: p.description } : {}),
      ...(spec.defaults?.[name] !== undefined ? { value: spec.defaults[name] } : {}),
    })),
    submit: { label: 'Submit', reply: 'Submit' },
  };
}

function decisionKind(d: Decision): DrawnNode {
  return {
    type: 'confirm',
    title: d.summary,
    tone: 'warning',
    details: [{ label: 'Action', value: d.action }, ...Object.entries(d.args).map(([key, v]) => ({ label: columnLabel(key), value: typeof v === 'object' && v !== null ? JSON.stringify(v) : (v as string | number | boolean | null) }))],
    confirm: { label: 'Approve', reply: 'Approve', done: 'Approved' },
    cancel: { label: 'Reject', reply: 'Reject', done: 'Rejected' },
  };
}

/** The kind that draws a registry choice; the hint's title names a record, a form and steps. */
export function toKind(resolved: Resolved, hint?: WidgetHint): DrawnNode {
  switch (resolved.id) {
    case 'table':
      return { type: 'table', rows: resolved.data };
    case 'line':
    case 'bar':
    case 'area': {
      const x = hint?.x ?? 'x';
      return { type: 'chart', rows: seriesToRows(resolved.data, x), x, y: resolved.data.series.map((s) => s.name), kind: resolved.id };
    }
    case 'fields':
      return { type: 'entity', title: hint?.title ? inWords(hint.title) : 'Details', fields: Object.entries(resolved.data).map(([key, value]) => ({ label: columnLabel(key), value: isIsoDate(value) ? dateCell(value) : value })) };
    case 'stat':
      return { type: 'metric', ...resolved.data };
    case 'form':
      return formKind(resolved.data, hint?.title);
    case 'confirmation':
      return decisionKind(resolved.data);
    case 'task':
      return { type: 'tracker', title: hint?.title ?? 'Steps', steps: resolved.data.map((s) => ({ label: s.title, state: STEP[s.state], runIds: s.runIds })) };
  }
}
