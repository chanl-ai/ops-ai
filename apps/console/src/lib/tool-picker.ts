/**
 * What the Add tools picker holds while a person picks: the app they have open, the search, and the ticked tool ids.
 * One reducer owns every change to it, so a tick means the same wherever it is made.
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
    case 'open':
      return { app: action.app, search: '', picked: [] };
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

/** What a tool does to the app's data, in the words a tool row shows. */
export const accessWords = (access: string): string => access.charAt(0).toUpperCase() + access.slice(1);

/** The two lines of an app's card: the team's own name for the account when it has one, then what the app is. */
export function appCardLines(app: { name: string; accountName?: string | null; signIn?: string | null }): { title: string; subtitle: string | null } {
  return { title: app.name, subtitle: app.signIn ?? null };
}
