import type { ModuleOperation, OperationChange } from '@/lib/types/tool-modules';

/** The currency of an operation's amount limit ("Per-call ceiling in CAD"); every sentence about the limit names it. */
export const AMOUNT_CURRENCY = 'CAD';

const ANSWER: Record<string, string> = { none: 'no approval', person: 'the person asked', reviewer: 'a reviewer asked' };
const count = (n: unknown) => (n === 1 ? 'one approval' : n === 2 ? 'two approvals' : `${String(n)} approvals`);

/** The value a change stages, in words: "one approval", "150 CAD". Null when the change names no setting. */
export function stagedValue(c: OperationChange): string | null {
  switch (c.field) {
    case 'approvers':
      return count(c.staged);
    case 'approvalMode':
      return c.staged == null ? 'the app’s setting' : (ANSWER[String(c.staged)] ?? String(c.staged));
    case 'amountMax':
      return `${String(c.staged)} ${AMOUNT_CURRENCY}`;
    case 'rateLimitPerMin':
      return `${String(c.staged)} a minute`;
    case 'stepUp':
      return c.staged ? 'on' : 'off';
    case 'access':
      return String(c.staged);
    default:
      return null;
  }
}

/** What a change sent to Security does, as the rest of a sentence ("raised the amount limit to 100 CAD"). */
export function looserSentence(c: OperationChange): string {
  const v = stagedValue(c);
  switch (c.field) {
    case 'approvers':
      return `went back to ${v} per call`;
    case 'approvalMode':
      return c.staged === 'none' ? 'lets it run without asking' : `changed who is asked to ${v}`;
    case 'amountMax':
      return `raised the amount limit to ${v}`;
    case 'rateLimitPerMin':
      return `set the rate limit to ${v}`;
    case 'stepUp':
      return `turned the approver’s step-up ${v}`;
    case 'access':
      return `made it a ${v}`;
    default:
      return c.detail.charAt(0).toLowerCase() + c.detail.slice(1);
  }
}

type LiveFields = Pick<ModuleOperation, 'approvers' | 'answer' | 'waits' | 'liveAnswer' | 'liveApprovers'>;

/** What calls run right now, from the service: while a looser change waits for Security, calls keep the published
 * answer and approver count, so the row's own values describe the staged change, not the calls. */
export function liveOf(op: LiveFields): { answer: ModuleOperation['answer']; waits: boolean; approvers: number } {
  const approvers = op.liveApprovers ?? op.approvers;
  if (op.liveAnswer === undefined || op.liveAnswer === op.answer) return { answer: op.answer, waits: !!op.waits, approvers };
  return { answer: op.liveAnswer, waits: op.liveAnswer === 'person' || op.liveAnswer === 'reviewer', approvers };
}

/** What a save made the tool do at once, as the rest of a sentence ("asks a reviewer before it runs"), read from what
 * calls run before and after it; null when calls run as before (a staged change, or nothing that asks more). */
export function appliedNowSentence(before: LiveFields, after: LiveFields | undefined): string | null {
  if (!after) return null;
  const was = liveOf(before);
  const now = liveOf(after);
  if (now.approvers > was.approvers) return `asks ${now.approvers === 2 ? 'two people' : 'one person'} to approve every call`;
  if (now.answer === was.answer && now.waits === was.waits) return null;
  if (now.answer === 'person' && now.waits) return 'asks the person before it runs';
  if (now.answer === 'reviewer' && now.waits) return 'asks a reviewer before it runs';
  return null;
}

/** The staged setting the page marks, by the control it belongs to; keyed on the service's `field`, never on the detail text. */
export function stagedFields(changes: OperationChange[] = []) {
  const text = (...fields: string[]) => {
    const c = changes.find((x) => x.field && fields.includes(x.field));
    return c ? (stagedValue(c) ?? undefined) : undefined;
  };
  return {
    access: text('access'),
    rate: text('rateLimitPerMin'),
    amount: text('amountMax'),
    approvers: text('approvers'),
    answer: text('approvalMode'),
    stepUp: text('stepUp'),
  };
}
