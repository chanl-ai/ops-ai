'use client';

import * as React from 'react';
import { Send } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { DialogShell } from '@/components/shared/dialog-shell';
import { DisabledReason } from '@/components/shared/disabled-reason';
import { LoadingButton } from '@/components/shared/loading-button';
import { useRequestRiskSignOff, type RiskProject } from '@/hooks/risk-queries';
import { ApiError } from '@/lib/api/contract';

const newReviewId = () => `rr_${Array.from(crypto.getRandomValues(new Uint8Array(20)), (b) => (b % 36).toString(36)).join('')}`;

// The route refuses these states too, in the same words; the button says why before anyone presses it.
const BLOCKED: Partial<Record<RiskProject['status'], string>> = {
  in_review: 'A sign-off is already waiting for this project.',
  approved: 'This project is already approved. Change a risk or retake the assessment to send it again.',
};

/**
 * Send for sign-off on a saved project's page, for a person with risk.manage. A refusal (no assessment yet, one
 * already waiting, already approved) shows in the dialog in the route's words and leaves the page as it was.
 */
export function SendSignOffButton({ projectId, name, status }: { projectId: string; name: string; status: RiskProject['status'] }) {
  const send = useRequestRiskSignOff(projectId);
  const reviewId = React.useRef<string | null>(null);
  const [open, setOpen] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const blocked = BLOCKED[status];
  const openDialog = () => {
    setError(null);
    setOpen(true);
  };
  // A double press lands both clicks before isPending disables the button, so the second one is dropped here.
  const sending = React.useRef(false);
  const sendNow = async () => {
    if (sending.current) return;
    sending.current = true;
    reviewId.current ??= newReviewId();
    try {
      await send.mutateAsync(reviewId.current);
      reviewId.current = null;
      setOpen(false);
      toast.success(`Sent ${name} for sign-off`);
    } catch (e) {
      // A refusal ends this id; a lost answer keeps it, so pressing again opens the same review.
      if (e instanceof ApiError && e.status === 409) reviewId.current = null;
      setError(e instanceof ApiError && e.message ? e.message : 'The project was not sent. Try again.');
    } finally {
      sending.current = false;
    }
  };
  return (
    <>
      <DisabledReason reason={blocked}>
        <Button variant="outline" onClick={openDialog} disabled={!!blocked} data-testid="risk-send-sign-off">
          <Send className="size-4" aria-hidden /> Request sign-off
        </Button>
      </DisabledReason>
      <DialogShell
        open={open}
        onOpenChange={(o) => !send.isPending && setOpen(o)}
        size="sm"
        title={`Send ${name} for sign-off?`}
        description="Its latest assessment goes to the Reviews queue, and the project shows In review until someone decides."
        footer={
          <div className="flex w-full justify-end gap-2">
            <Button variant="outline" onClick={() => setOpen(false)} disabled={send.isPending}>
              Cancel
            </Button>
            <LoadingButton isLoading={send.isPending} onClick={() => void sendNow()} data-testid="risk-send-sign-off-confirm">
              Request sign-off
            </LoadingButton>
          </div>
        }
      >
        {error && (
          <p role="alert" className="text-sm text-destructive-text" data-testid="risk-send-sign-off-error">
            {error}
          </p>
        )}
      </DialogShell>
    </>
  );
}
