import type { KnowledgeChange } from '@/lib/types/knowledge-changes';

/** A change a person may approve or reject now: an FAQ draft, or a changed document held for review. */
export const decidable = (c: KnowledgeChange) => c.canDecide && (c.status === 'pending' || c.status === 'source_changed');

/** Only an FAQ draft has a question and answer to edit; a held document is approved or rejected as it stands. */
export const editable = (c: KnowledgeChange) => c.origin === 'generated_faq' && decidable(c);
