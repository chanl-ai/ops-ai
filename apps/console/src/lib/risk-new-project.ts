import type { NewRiskProject } from '@/hooks/risk-queries';

/** What the New project form holds when Create is pressed. `subject` ids are `agent:<id>` or `workflow:<id>`. */
export interface NewProjectValues {
  name: string;
  kind: 'outside_system' | 'vendor_feature' | 'model' | 'built_here' | 'other';
  subject: { id: string; label: string } | null;
  businessLine: string;
  residual: 'unrated' | 'high' | 'medium' | 'low';
  usesAi: boolean;
}

/**
 * The create request for the form. A project built here takes its kind from the agent or workflow it stands for (the
 * route refuses a subject on any other kind, and a built-here kind without one); "Something else" sends no kind, which
 * the portfolio shows as Other.
 */
export function newProjectBody(id: string, v: NewProjectValues): NewRiskProject {
  const subjectKind = v.kind === 'built_here' && v.subject ? (v.subject.id.startsWith('agent:') ? 'agent' : 'workflow') : null;
  return {
    id,
    name: v.name.trim(),
    kind: subjectKind ?? (v.kind === 'built_here' || v.kind === 'other' ? null : v.kind),
    subject: subjectKind && v.subject ? { kind: subjectKind, id: v.subject.id.slice(subjectKind.length + 1) } : null,
    businessLine: v.businessLine || null,
    residual: v.residual === 'unrated' ? null : v.residual,
    usesAi: v.usesAi,
  };
}

export interface CreateRefusal {
  status?: number;
  message: string;
  details?: { field?: string };
}

const FIELDS = ['name', 'subject', 'businessLine'] as const;

/**
 * Where a refused create is shown. A 400 names its field; a 409 for the project name sits under Name. The other 409s
 * (the agent or workflow already has a project, a knowledge base has the name) and every other refusal belong to the
 * dialog, in the server's words, because they are not about one field. The server gives the three 409s one code, so
 * the name case is told apart by its wording.
 */
export function placeRefusal(e: CreateRefusal, name: string): { field: (typeof FIELDS)[number] | 'root'; message: string } {
  const field = FIELDS.find((f) => f === e.details?.field);
  // The server words a 400 as "field: what to fix"; the field already says which.
  if (e.status === 400 && field) return { field, message: e.message.replace(/^\w+: /, '') };
  if (e.status === 409 && /risk project named/.test(e.message)) return { field: 'name', message: `A project named ${name} already exists in this team. Choose another name.` };
  return { field: 'root', message: e.message };
}
