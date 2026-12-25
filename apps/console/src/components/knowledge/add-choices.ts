/**
 * Whether Add data source offers Connect an app. Off until the knowledge service serves the list of apps the dialog
 * shows; the dialog and its list stay in the code behind this one switch, which every way into them reads. A website
 * needs no such list, so it is its own item and is always offered.
 */
export const CONNECT_APP_SHOWN = false;

export type Choice = 'files' | 'text' | 'website' | 'apps' | 'attach';

/** The items of a knowledge base's Add data source menu, in order; each opens the dialog titled like it. */
const CHOICES: readonly { value: Choice; label: string; description: string }[] = [
  { value: 'files', label: 'Upload files', description: 'PDF, Word, Excel, PowerPoint, CSV, text; a folder too' },
  { value: 'text', label: 'Write a page', description: 'Type or paste its text' },
  { value: 'website', label: 'Website or sitemap', description: 'The pages of a site, by its address or sitemap' },
  { value: 'apps', label: 'Connect an app', description: 'A website, one of your apps, or items your systems push' },
  { value: 'attach', label: 'Use an existing source', description: 'One the team already has' },
];

export const CHOICE_LABEL = Object.fromEntries(CHOICES.map((c) => [c.value, c.label])) as Record<Choice, string>;

/** Whether the menu offers `choice`: Connect an app follows its switch, the rest are always offered. */
export const offers = (choice: Choice, connectApp: boolean = CONNECT_APP_SHOWN): boolean => choice !== 'apps' || connectApp;

export const addChoices = (connectApp: boolean = CONNECT_APP_SHOWN) => CHOICES.filter((c) => offers(c.value, connectApp));

/** The empty Sources tab's words and first action, which name a website or an app only when one can be added. */
export function emptySources(connectApp: boolean = CONNECT_APP_SHOWN): { description: string; action: { label: string; opens: Choice } } {
  if (connectApp) return { description: 'Add a website, connect an app, or upload files.', action: { label: 'Add a website or app', opens: 'apps' } };
  return { description: 'Upload files, write a page, or attach a source the team already has.', action: { label: 'Upload files', opens: 'files' } };
}

/** The empty Documents tab's hint to a person who may add data. */
export function emptyDocumentsHint(connectApp: boolean = CONNECT_APP_SHOWN): string {
  return `Drop files or a folder above, or choose Add data source to add ${connectApp ? 'a website, an app or typed text' : 'typed text or a source the team already has'}.`;
}
