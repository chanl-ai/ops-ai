import type { ErrorClass } from '@/lib/types/knowledge';

/** What each class of read error is called to a person. A plain module so the document core's node tests can import it. */
export const ERROR_CLASS_LABEL: Record<ErrorClass, string> = { parse: 'Parse', no_text: 'No readable text', fetch: 'Fetch', permission: 'Permission', too_large: 'Too large', rate_limited: 'Rate limited', scan: 'Virus scan' };
