/** What the screens say and show of a deleted document. */

/** The "Deleted" screen takes the document's place, unless words typed in it are still only on this page. */
export const showsDeleted = (deleted: boolean, unsaved: boolean) => deleted && !unsaved;

/** Before deleting. `days` is the service's number; where it gives none, none is said. */
export const wayBack = (days: number | undefined) => (days ? `You have ${days} days to bring it back.` : 'You can bring it back from Deleted.');

/** After deleting. `until` is the date the service answered. */
export const broughtBack = (until: string | null | undefined) => (until ? `can be brought back until ${new Date(until).toLocaleDateString('en-CA', { month: 'short', day: 'numeric' })}.` : 'can be brought back from Deleted.');
