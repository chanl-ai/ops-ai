import { z } from 'zod';

import type { NewRiskProject } from '@/hooks/risk-queries';

/** The kinds a person picks between in the New project and Edit project forms. */
export const KINDS = ['outside_system', 'vendor_feature', 'model', 'built_here', 'other'] as const;
export const KIND_CHOICES = [
  { value: 'outside_system', title: 'Outside system', description: 'A system your company runs outside Ops AI' },
  { value: 'vendor_feature', title: 'Vendor feature', description: 'An AI feature inside a vendor’s product' },
  { value: 'model', title: 'Model', description: 'A model your company trains or buys' },
  { value: 'built_here', title: 'Agent or workflow built here', description: 'Pick it below; the project follows its changes' },
  { value: 'other', title: 'Something else', description: 'Any other change the second line reviews' },
];

/** The fields both project forms hold; the New project form adds the rating. */
export const projectFields = {
  name: z.string().trim().min(1, 'Name the project.').max(120, 'Keep the name to 120 characters or fewer.'),
  kind: z.enum(KINDS, { error: 'Choose what kind of project this is.' }),
  subject: z.object({ id: z.string(), label: z.string() }).nullable(),
  businessLine: z.string(),
  usesAi: z.boolean(),
  owner: z.object({ id: z.string(), label: z.string() }).nullable(),
};

/** A project built here stands for one agent or workflow, so the form asks for it. */
export function needsSubject(v: { kind: string; subject: unknown }, ctx: z.RefinementCtx): void {
  if (v.kind === 'built_here' && !v.subject) ctx.addIssue({ code: 'custom', path: ['subject'], message: 'Pick the agent or workflow this project stands for.' });
}

/** What the New project form holds when Create is pressed. `subject` ids are `agent:<id>` or `workflow:<id>`. */
export interface NewProjectValues {
  name: string;
  kind: 'outside_system' | 'vendor_feature' | 'model' | 'built_here' | 'other';
  subject: { id: string; label: string } | null;
  businessLine: string;
  residual: 'unrated' | 'high' | 'medium' | 'low';
  usesAi: boolean;
  /** A teammate picked as owner, by user id; null leaves the creator as owner. */
  owner?: { id: string; label: string } | null;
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
    ...(v.owner ? { ownerUserId: v.owner.id } : {}),
  };
}

export interface CreateRefusal {
  status?: number;
  code?: string;
  message: string;
  details?: { field?: string; projectId?: string };
}

const FIELDS = ['name', 'subject', 'businessLine', 'owner'] as const;
// The form holds the owner as a picked person; the request sends only the user id.
const FORM_FIELD: Record<string, string> = { ownerUserId: 'owner' };

/**
 * Where a refused create is shown. The server names the field a refusal is about (a 400, and the 409s `name_taken` and
 * `subject_taken`), so the message sits under that field; any other refusal belongs to the dialog, in the server's words.
 */
export function placeRefusal(e: CreateRefusal): { field: (typeof FIELDS)[number] | 'root'; message: string; projectId?: string } {
  const named = e.details?.field;
  const field = FIELDS.find((f) => f === (named && (FORM_FIELD[named] ?? named)));
  // A refusal naming a saved project (already_created, subject_taken) carries its id, so the dialog links to it.
  const saved = e.details?.projectId ? { projectId: e.details.projectId } : {};
  // The server words a 400 as "field: what to fix"; the field already says which.
  if (field) return { field, message: e.message.replace(/^\w+: /, ''), ...saved };
  return { field: 'root', message: e.message, ...saved };
}

/**
 * Whether a refused create spent its id: kb-service never makes a base again under the id of a deleted one
 * (`id_retired`), and an id another team holds stays theirs (`id_taken`), so the next press needs a new id. Any other
 * refusal keeps the id, so pressing again repairs or returns what the first press made.
 */
export function idSpent(e: unknown): boolean {
  const code = typeof e === 'object' && e !== null ? (e as CreateRefusal).code : undefined;
  return code === 'id_retired' || code === 'id_taken';
}
