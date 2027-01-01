/** A chat's unsent draft, kept in this tab only, so signing in again after the session ends brings it back. */
const DRAFT = 'ops.chat.draft.';

/** The draft of a chat not started yet. One about a document is that document's, and is shown with no other. */
export const newChatDraft = (documentId?: string) => (documentId ? `new:${documentId}` : 'new');

export function readDraft(key?: string): string {
  if (!key) return '';
  try {
    return window.sessionStorage.getItem(DRAFT + key) ?? '';
  } catch {
    return '';
  }
}

export function writeDraft(key: string | undefined, text: string) {
  if (!key) return;
  try {
    if (text) window.sessionStorage.setItem(DRAFT + key, text);
    else window.sessionStorage.removeItem(DRAFT + key);
  } catch {
    // No storage: the draft lasts until the page goes, as before.
  }
}

/** Forgets every kept draft; signing out calls it, so a shared machine never shows the last person's words. */
export function clearChatDrafts() {
  try {
    for (const k of Object.keys(window.sessionStorage)) if (k.startsWith(DRAFT)) window.sessionStorage.removeItem(k);
  } catch {
    // No storage, nothing kept.
  }
}
