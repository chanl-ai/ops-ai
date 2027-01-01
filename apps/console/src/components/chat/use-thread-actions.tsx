'use client';

import { toast } from 'sonner';

import { StepUpCancelled, useStepUpGate } from '@/components/auth/reauth-dialog';
import { ASK_TOOL } from '@/components/chat/question-card';
import { waitsForSameAnswer } from '@/components/reviews/decision-toast';
import { type useChatThread, useDecideFromChat, useMessageFeedback, useSendMessage, useWidgetAction } from '@/hooks/chat-queries';
import type { MessageFeedback, WidgetAction } from '@/lib/types/chat';

/**
 * What a person does to a thread's replies besides sending: copy, rate, and act on a widget (an approval with the same
 * step-up as in Reviews; an agent's question, whose answer is sent as the next message). Shared by the chat page and an agent's test panel so both behave the same.
 * `stepUpDialog` must be rendered once by the caller.
 */
/** Refusals that mean the card on screen is out of date: the thread is read again and the person told. */
const OUT_OF_DATE: Record<string, string> = {
  approval_changed: 'This approval was already decided.',
  already_decided: 'This approval was already decided.',
  already_answered: 'This question was already answered.',
  run_not_waiting: 'This run no longer waits.',
};

export function useThreadActions(threadId: string | undefined, thread: ReturnType<typeof useChatThread>) {
  const feedback = useMessageFeedback();
  const widgetAction = useWidgetAction();
  const decide = useDecideFromChat();
  const chat = useSendMessage();
  // Approving from a chat widget needs the same step-up as in Reviews when the API marks it; the API enforces it.
  const stepUp = useStepUpGate();

  const copy = (text: string, what = 'Answer copied') =>
    navigator.clipboard.writeText(text).then(
      () => toast.success(what),
      () => toast.error('Couldn’t copy', { description: 'The browser blocked clipboard access.' }),
    );

  const onFeedback = (messageId: string, fb: MessageFeedback | null) => {
    if (!threadId) return;
    feedback.mutate(
      { threadId, messageId, feedback: fb },
      { onSuccess: () => fb?.rating === 'down' && toast.success('Thanks. The agent’s owner will see this.'), onError: (e) => toast.error('Couldn’t save feedback', { description: e.message }) },
    );
  };

  const onWidgetAction = async (messageId: string, widgetId: string, action: WidgetAction) => {
    if (!threadId) return;
    try {
      const target = thread.data?.messages.find((m) => m.id === messageId)?.widgets?.find((x) => x.id === widgetId);
      const money = action.type === 'approve' && target?.kind === 'approval' && !!target.stepUp;
      if (target?.kind === 'approval' && target.askFirst && action.type !== 'submit') {
        // The person's own answer before their app changes something: the chat's widget route, which remembers
        // Allow for this chat; the resumed reply comes back with the thread.
        await widgetAction.mutateAsync({ threadId, messageId, widgetId, action: { ...action, approvalId: target.approvalId } });
        await thread.refetch();
        toast.success(action.type === 'reject' ? 'Denied. Nothing was changed.' : 'Allowed');
        return;
      }
      if (target?.kind === 'approval' && action.type !== 'submit') {
        // The decision goes to Reviews' route; the card's new state comes back with the thread.
        await stepUp.withStepUp(
          'Approving this action',
          (stepUpToken) =>
            decide.mutateAsync({ threadId, approvalId: target.approvalId, decision: action.type === 'approve' ? 'approved' : 'rejected', reason: action.type === 'reject' ? action.reason : undefined, stepUpToken: action.type === 'approve' ? stepUpToken : undefined }),
          { upfront: money },
        );
        const fresh = (await thread.refetch()).data?.messages.find((m) => m.id === messageId)?.widgets?.find((x) => x.id === widgetId);
        const second = fresh?.kind === 'approval' && fresh.state === 'awaiting_second';
        toast.success(action.type === 'reject' ? `Rejected ${target.reviewId}` : second ? `Your approval is recorded on ${target.reviewId}` : `Approved ${target.reviewId}`, {
          description: second ? waitsForSameAnswer() : 'The decision is on the review and in the audit trail.',
        });
        return;
      }
      const w = await widgetAction.mutateAsync({ threadId, messageId, widgetId, action });
      // By the card that was answered as well as the one that came back: a question's answer is never a notice.
      if (w.kind === 'form' && (w.tool === ASK_TOOL || (target?.kind === 'form' && target.tool === ASK_TOOL))) {
        // The agent's question: the answer goes back as the person's next message, and the agent carries on from it.
        await thread.refetch();
        if (w.result) void chat.send(threadId, { content: w.result });
        return;
      }
      if (w.kind === 'form' && w.result) toast.success(w.result);
    } catch (e) {
      if (e instanceof StepUpCancelled) return;
      // A question's card says what was wrong with an answer where the answer is.
      const asked = thread.data?.messages.find((m) => m.id === messageId)?.widgets?.find((x) => x.id === widgetId);
      if (asked?.kind === 'form' && asked.tool === ASK_TOOL && (e as { status?: number }).status === 400) throw e;
      const code = (e as { code?: string }).code ?? '';
      // The service's own words for a decision already on its way (or a reply still running).
      const outOfDate = code === 'run_active' ? (e as Error).message : OUT_OF_DATE[code];
      if (outOfDate) {
        await thread.refetch();
        toast.error(outOfDate);
        return;
      }
      toast.error(action.type === 'submit' ? 'Couldn’t submit' : `Couldn’t ${action.type}`, { description: (e as Error).message });
    }
  };

  return { copy, onFeedback, onWidgetAction, stepUpDialog: stepUp.dialog };
}
