import type { ItemWithDetail } from '@/lib/types/knowledge';

/** What a document's two views, the sheet and the full page, both say about it before any text: why it was not read,
 * why it is not searched, and what a refusal says. One model, drawn by `DocumentNotices`, so one document reads the
 * same in either view. */
export type CoreNotice = {
  kind: 'failed' | 'held' | 'excluded' | 'duplicate' | 'superseded';
  title: string;
  body: string;
  /** Whether the notice offers a retry (a read that failed is tried again by syncing its source). */
  retry: boolean;
};

const ERROR_CLASS = { parse: 'Parse', fetch: 'Fetch', permission: 'Permission', too_large: 'Too large', rate_limited: 'Rate limited', scan: 'Virus scan' } as const;

type CoreItem = Pick<ItemWithDetail, 'status' | 'versionStatus'> &
  Partial<Pick<ItemWithDetail, 'error' | 'errorClass' | 'held' | 'excludedBy' | 'duplicateOf' | 'duplicateCopy' | 'supersededBy'>>;

export function documentCore(item: CoreItem): { notices: CoreNotice[] } {
  const notices: CoreNotice[] = [];
  if (item.status === 'failed') {
    const kind = item.errorClass ? `${ERROR_CLASS[item.errorClass]} error. ` : '';
    notices.push({ kind: 'failed', title: item.error || 'This document could not be read.', body: `${kind}Fix the file at the source or upload an unlocked copy, then sync the source.`, retry: true });
  }
  if (item.status === 'held' && item.held) {
    const names = item.held.kbNames.join(', ');
    notices.push({ kind: 'held', title: `Held: missing ${item.held.missing.join(', ')}`, body: `${names} ${item.held.kbNames.length === 1 ? 'requires' : 'require'} these fields, so this document is stored but not indexed or searched.`, retry: false });
  }
  if (item.status === 'excluded') {
    notices.push({ kind: 'excluded', title: item.excludedBy ?? 'Excluded', body: 'Change the source’s rules to bring it back; the next sync then indexes it.', retry: false });
  }
  if (item.duplicateOf) {
    const copy = item.duplicateCopy;
    notices.push({
      kind: 'duplicate',
      title: `Indexed once, as ${copy?.title ?? 'another document'}`,
      body: copy ? `The content is identical to the copy in ${copy.sourceName}, so search returns that one.` : "The content is identical to another document's, so search returns that one.",
      retry: false,
    });
  }
  if (item.versionStatus === 'superseded') {
    notices.push({ kind: 'superseded', title: `Superseded by ${item.supersededBy}`, body: 'Kept and searchable only for questions asked as of a date when this version was in force.', retry: false });
  }
  return { notices };
}

/** What a refused document says: one sentence, whatever the server answered. */
documentCore.refusal = (status: number, _detail: string): string =>
  status === 403 || status === 404 ? 'You do not have access to this document. Ask a member of the team that owns it, or switch to that team.' : 'This document could not be opened. Try again in a moment.';

const WORD = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
const DECK = 'application/vnd.openxmlformats-officedocument.presentationml.presentation';
const SHEET = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

/** What the original's pane says when a file has no drawn pages: the reason, and where the text is. Word files and
 * decks are drawn as pages by the converter; a system without one, or a file it could not draw, reads them as text. */
documentCore.undrawn = (mime: string): string => {
  if (mime === WORD) return 'This Word file is not drawn as pages on this system, so its text is shown instead. Download the file to see the layout.';
  if (mime === DECK) return 'This deck is not drawn as pages on this system, so its slide text is shown instead. Download the file to see the slides.';
  if (mime === SHEET) return 'Drawn pages are not available for spreadsheets yet. The text and tables are shown instead; download the file to open the sheet.';
  return 'This kind of file is read as plain text, so there are no pages to draw. Download the file to open it.';
};
