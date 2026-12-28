/**
 * Whether Add data source offers Connect an app: the one switch every way into the dialog reads. A website is its
 * own item and is always offered.
 */
export const CONNECT_APP_SHOWN = true;

export type Choice = 'files' | 'text' | 'website' | 'apps' | 'attach';

/** The items of a knowledge base's Add data source menu, in order; each opens the dialog titled like it. */
const CHOICES: readonly { value: Choice; label: string; description: string }[] = [
  { value: 'files', label: 'Upload files', description: 'PDF, Word, Excel, PowerPoint, CSV, text; a folder too' },
  { value: 'text', label: 'Write a page', description: 'Type or paste its text' },
  { value: 'website', label: 'Website or sitemap', description: 'The pages of a site, by its address or sitemap' },
  { value: 'apps', label: 'Connect an app', description: 'Zendesk, SharePoint, Confluence and other apps' },
  { value: 'attach', label: 'Use an existing source', description: 'One the team already has' },
];

export const CHOICE_LABEL = Object.fromEntries(CHOICES.map((c) => [c.value, c.label])) as Record<Choice, string>;

/** Whether the menu offers `choice`: Connect an app follows its switch, the rest are always offered. */
export const offers = (choice: Choice, connectApp: boolean = CONNECT_APP_SHOWN): boolean => choice !== 'apps' || connectApp;

export const addChoices = (connectApp: boolean = CONNECT_APP_SHOWN) => CHOICES.filter((c) => offers(c.value, connectApp));

/** The empty Sources tab's words and first action: only what keeps feeding the base, and an app only when one can be added. */
export function emptySources(connectApp: boolean = CONNECT_APP_SHOWN): { description: string; action: { label: string; opens: Choice } } {
  if (connectApp) return { description: 'Add a website or connect an app, and its documents follow every change there.', action: { label: 'Connect an app', opens: 'apps' } };
  return { description: 'Add a website, and its documents follow every change there.', action: { label: 'Website or sitemap', opens: 'website' } };
}

/** The empty Documents tab's hint to a person who may add data. */
export function emptyDocumentsHint(connectApp: boolean = CONNECT_APP_SHOWN): string {
  return `Drop files or a folder above, or choose Add data source to add ${connectApp ? 'a website, an app or typed text' : 'typed text or a source the team already has'}.`;
}
