import type { ItemText, ItemWithDetail } from '@/lib/types/knowledge';

import { ERROR_CLASS_LABEL } from './error-class-label.ts';
import { stillAnswers } from './still-answers.ts';

/** What a document's two views, the sheet and the full page, both say about it before any text: why it was not read,
 * why it is not searched, and what a refusal says. One model, drawn by `DocumentNotices`, so one document reads the
 * same in either view. */
export type CoreNotice = {
  kind: 'failed' | 'answering' | 'held' | 'excluded' | 'duplicate' | 'warning' | 'superseded';
  title: string;
  body: string;
  /** Whether the notice offers a retry (a read that failed is tried again by syncing its source). */
  retry: boolean;
};

type CoreItem = Pick<ItemWithDetail, 'status' | 'versionStatus'> &
  Partial<Pick<ItemWithDetail, 'error' | 'errorClass' | 'held' | 'excludedBy' | 'duplicateOf' | 'duplicateCopy' | 'supersededBy' | 'warning' | 'answeringVersion'>>;

export function documentCore(item: CoreItem): { notices: CoreNotice[] } {
  const notices: CoreNotice[] = [];
  if (item.status === 'failed') {
    // "No readable text" already says what was wrong; the other labels name the step that failed and take "error".
    const kind = item.errorClass ? `${ERROR_CLASS_LABEL[item.errorClass]}${item.errorClass === 'no_text' ? '' : ' error'}. ` : '';
    notices.push({ kind: 'failed', title: item.error || 'This document could not be read.', body: `${kind}Fix the file at the source or upload an unlocked copy, then sync the source.`, retry: true });
  }
  if (item.answeringVersion) {
    const why = item.status === 'failed' ? 'The newest version could not be read, for the reason above.' : 'The newest version is still being read.';
    notices.push({ kind: 'answering', title: stillAnswers(item.answeringVersion), body: why, retry: false });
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
  // A duplicate's warning says what its own notice says.
  if (item.warning && !item.duplicateOf) {
    notices.push({ kind: 'warning', title: 'Read with a note', body: item.warning, retry: false });
  }
  if (item.versionStatus === 'superseded') {
    notices.push({ kind: 'superseded', title: `Superseded by ${item.supersededBy}`, body: 'Kept and searchable only for questions asked as of a date when this version was in force.', retry: false });
  }
  return { notices };
}

/** What a document or base that cannot be opened says, one sentence for each case: gone, not yours, or a failed load.
 * It says what happened and what to do, whatever the server answered. */
documentCore.refusal = (status: number, what = 'document'): string => {
  if (status === 404) return `This ${what} was not found. It may have been deleted, or belong to another team. Go back and choose another.`;
  if (status === 403) return `You do not have access to this ${what}. Ask a member of the team that owns it, or switch to that team.`;
  return `This ${what} could not be opened. Try again in a moment.`;
};

const WORD = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
const DECK = 'application/vnd.openxmlformats-officedocument.presentationml.presentation';

/** How many pages the page stepper turns: the pages of a document whose text is read page by page and whose pages come
 * from its source, 0 for any other. A PDF, a picture and a deck have source pages, and so does a Word file once the
 * converter has drawn it (it has a rendition); a long plain text file does not, and stays one scrolled view even though
 * the reader marks it paged unless told otherwise. It does not depend on the file being drawn: a deck with no converter
 * still has its text slide by slide, and the stepper turns that text. */
documentCore.stepPages = (text: (Pick<ItemText, 'paged' | 'pages'> & Partial<Pick<ItemText, 'mimeType' | 'renditionId'>>) | undefined): number => {
  if (!text?.paged) return 0;
  const mime = text.mimeType ?? '';
  const sourcePages = mime === 'application/pdf' || mime === DECK || mime.startsWith('image/') || Boolean(text.renditionId);
  return sourcePages ? text.pages.length : 0;
};

/** The tab the document sheet opens on. A citation to a page of an original drawn as pages opens that page on Content;
 * a citation to a passage or a page of any other document opens Passages; with no citation it opens Content. It is
 * worked out while the sheet renders, because a Content tab that mounts for one render asks for the file's signed link. */
documentCore.startTab = ({ atPage, citedPiece, page }: { atPage?: number; citedPiece?: number; page?: number }): 'content' | 'pieces' =>
  atPage ? 'content' : citedPiece || page ? 'pieces' : 'content';

const squash = (x: string) => x.replace(/\s+/g, ' ').trim().toLowerCase();

/** The paragraph a card's claim opens: the one holding the claim's quoted words. While the page the claim sits on is
 * still loading (the page before it is shown), it waits, so the paragraph of the wrong page is never chosen; `none`
 * when the page has no paragraph with those words. */
documentCore.claimTarget = (blocks: { id: string; text: string }[], quote: string, loading: boolean): { state: 'wait' | 'none' | 'found'; id?: string } => {
  if (loading) return { state: 'wait' };
  const needle = squash(quote);
  const hit = needle ? blocks.find((b) => squash(b.text).includes(needle)) : undefined;
  return hit ? { state: 'found', id: hit.id } : { state: 'none' };
};

const MIN_RUN = 4;
const wordsOf = (x: string) => x.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];

/** The longest run of consecutive words two texts share, in words. */
function sharedRun(a: string[], b: string[]): number {
  let best = 0;
  let before = new Array<number>(b.length + 1).fill(0);
  for (const word of a) {
    const row = new Array<number>(b.length + 1).fill(0);
    for (let j = 0; j < b.length; j++) {
      if (word !== b[j]) continue;
      row[j + 1] = before[j] + 1;
      if (row[j + 1] > best) best = row[j + 1];
    }
    before = row;
  }
  return best;
}

/** The paragraph a found passage's link opens: the first one, in reading order, that shares a run of words with the
 * passage. A passage is cut by size, so it can start in the middle of a paragraph, run over several, and carry a title
 * in front that the page does not show; its words are compared, never its characters. Waits while the page is loading,
 * as a claim does. */
documentCore.passageTarget = (blocks: { id: string; text: string }[], passage: string, loading: boolean): { state: 'wait' | 'none' | 'found'; id?: string } => {
  if (loading) return { state: 'wait' };
  const wanted = wordsOf(passage);
  const enough = Math.min(MIN_RUN, wanted.length);
  const hit = enough ? blocks.find((b) => sharedRun(wordsOf(b.text), wanted) >= enough) : undefined;
  return hit ? { state: 'found', id: hit.id } : { state: 'none' };
};

/** Every paragraph of a page a passage runs over: the one its link opens, then those after it for as long as each
 * shares a run of words with the passage, or is shorter than a run and wholly in it (a heading between two). */
documentCore.passageBlocks = (blocks: { id: string; text: string }[], passage: string): string[] => {
  const start = blocks.findIndex((b) => b.id === documentCore.passageTarget(blocks, passage, false).id);
  if (start < 0) return [];
  const wanted = wordsOf(passage);
  const ids = [blocks[start].id];
  for (const block of blocks.slice(start + 1)) {
    const words = wordsOf(block.text);
    if (!words.length) continue;
    if (sharedRun(words, wanted) < Math.min(MIN_RUN, words.length)) break;
    ids.push(block.id);
  }
  return ids;
};
