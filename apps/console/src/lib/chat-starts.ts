import { listed } from './format.ts';
import type { NavNeed } from './nav.ts';

type Allows = (needs: NavNeed) => boolean | undefined;

const TASKS: NavNeed = { area: 'reviews', action: 'view' };
const CASES: NavNeed = { area: 'cases', action: 'view' };
const START_RUNS: NavNeed = { area: 'workflows', action: 'run' };
const RUNS: NavNeed = { area: 'workflows', action: 'view' };

/** A general way to begin a chat when nothing waits, sent as the first message; the Ops Assistant answers it with cards. */
export interface Start {
  id: string;
  label: string;
  detail: string;
  text: string;
  /** What the person must hold: the cell of the page the answer links to, or of the action it offers. */
  needs: NavNeed;
}

const STARTS: Start[] = [
  { id: 'needs', label: 'What needs me today', detail: 'Your Human Tasks, oldest first', text: 'What needs me today?', needs: TASKS },
  { id: 'case', label: 'Find a case', detail: 'By customer, subject or status', text: 'Find my open cases', needs: CASES },
  { id: 'start', label: 'Start a workflow', detail: 'From its start form', text: 'Which workflows can I start?', needs: START_RUNS },
  { id: 'run', label: 'What happened to a run', detail: 'Its steps so far', text: 'What happened to my latest run?', needs: RUNS },
];

/** The starts this person may use; none while their permissions load. */
export const startsFor = (allows: Allows): Start[] => STARTS.filter((s) => allows(s.needs) === true);

const anyOf = (parts: string[]) => listed(parts, 'or', { comma: true });

/** Chat home's line under the greeting and its message box's hint, naming only what this person may do. */
export function homeWords(allows: Allows): { lede: string; placeholder: string } {
  const may = (needs: NavNeed, words: string) => (allows(needs) === true ? [words] : []);
  const more = [...may(CASES, 'find a case or customer'), ...may(START_RUNS, 'start a workflow')];
  return {
    lede: `${anyOf(['anything', ...may(START_RUNS, 'start a workflow'), ...may(TASKS, 'pick up a task')])}.`,
    placeholder: `${more.length ? anyOf(['Ask', ...more]) : 'Ask anything'}…`,
  };
}
