/**
 * What the Add tools picker holds while a person picks: the app they have open, the search, and the ticked tool ids.
 * One reducer owns every change to it, so a tick means the same wherever it is made: on a tool row, on a search match
 * under an app card, or by Select all. Opening another app or typing a search never drops a tick, since a job that
 * needs tools from three apps is one visit to the dialog; only a second tick or Clear does.
 */
export interface PickerState<A> {
  app: A | null;
  search: string;
  picked: string[];
}

export type PickerAction<A> =
  | { type: 'open'; app: A | null }
  | { type: 'search'; search: string }
  | { type: 'toggle'; id: string }
  | { type: 'tick'; ids: string[] }
  | { type: 'clear' };

export function pickerReducer<A>(state: PickerState<A>, action: PickerAction<A>): PickerState<A> {
  switch (action.type) {
    // The search box means something else in each step (apps and tools, then one app's tools), so it starts empty.
    case 'open':
      return { ...state, app: action.app, search: '' };
    case 'search':
      return { ...state, search: action.search };
    case 'toggle':
      return { ...state, picked: state.picked.includes(action.id) ? state.picked.filter((id) => id !== action.id) : [...state.picked, action.id] };
    case 'tick':
      return { ...state, picked: [...state.picked, ...action.ids.filter((id) => !state.picked.includes(id))] };
    case 'clear':
      return { ...state, picked: [] };
  }
}

/** What a tool does to the app's data, in the words a tool row shows. Only a read tool is said to read: a write, and a
 * workflow or agent that may do anything, say it changes data. */
export const accessWords = (access: string): string => (access === 'read' ? 'Reads' : 'Changes data');

/** The two lines of an app's card: the team's own name for the account when it has one, then what the app is. */
export function appCardLines(app: { name: string; accountName?: string | null; signIn?: string | null }): { title: string; subtitle: string | null } {
  const named = app.accountName && app.accountName !== app.name ? app.accountName : null;
  return { title: named ?? app.name, subtitle: [named ? app.name : null, app.signIn].filter(Boolean).join(' · ') || null };
}
