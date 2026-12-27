/** A project's kind in words; a project with none is "Other", the same word on its row, filter and page. */
export const KIND_WORDS = {
  vendor_feature: 'Vendor feature',
  agent: 'Agent',
  workflow: 'Workflow',
  model: 'Model',
  outside_system: 'Outside system',
  other: 'Other',
} as const;
export const kindWord = (kind: keyof typeof KIND_WORDS | null | undefined) => KIND_WORDS[kind ?? 'other'];

/**
 * The agent or workflow a project stands for, by its current name. "Removed" is said only when the agents service no
 * longer has it; a name that could not be read (slow or refused) is said as that, so a delay never reads as a deletion.
 */
export const subjectWords = (s: { name: string | null; removed: boolean } | null | undefined) =>
  !s ? null : s.removed ? 'Subject removed' : (s.name ?? 'Name could not be loaded');

/**
 * The words under a project's name: its business line and whether it uses AI, led by its kind where the page has no
 * Kind column. Only the parts a project has are joined, so a project with no business line has no stray separator.
 */
export const projectLine = (p: { kind?: keyof typeof KIND_WORDS | null; businessLine?: string | null; usesAi: boolean }, withKind = false) =>
  [withKind ? kindWord(p.kind) : null, p.businessLine || null, p.usesAi ? 'uses AI' : null].filter(Boolean).join(' · ');
