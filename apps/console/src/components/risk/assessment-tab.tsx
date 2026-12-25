'use client';

import * as React from 'react';
import { ClipboardCheck, PencilLine } from 'lucide-react';
import { toast } from 'sonner';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Label } from '@/components/ui/label';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Textarea } from '@/components/ui/textarea';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { SaveProblem } from '@/components/shared/save-problem';
import { RiskBadge } from '@/components/status-badges';
import { useCan } from '@/hooks/me-queries';
import {
  type RiskAssessment,
  type RiskAssessmentAnswers,
  type RiskAssessmentForm,
  type RiskLevel,
  useRiskAssessment,
  useRiskAssessmentForm,
  useSetRiskLevel,
  useSubmitRiskAssessment,
} from '@/hooks/risk-queries';

import { ProjectLevelBadge } from './risk-parts';

type Question = keyof RiskAssessmentAnswers & string;

const REVIEW_WORDS = { privacy: 'Privacy review', vendor: 'Vendor review', sign_off: 'Sign-off', question: 'Question for the project' } as const;
const REVIEW_STATUS_WORDS = { waiting: 'Waiting', approved: 'Approved', rejected: 'Rejected', ended: 'Ended', asked_again: 'Asked again' } as const;
const cap = (s: string) => s[0]!.toUpperCase() + s.slice(1);
// Kept until a save succeeds, so Save pressed again after a lost answer returns the first save.
const newAssessmentId = () => `ra_${Array.from(crypto.getRandomValues(new Uint8Array(20)), (b) => (b % 36).toString(36)).join('')}`;
const optionWords = (form: RiskAssessmentForm, key: string, value: string | undefined) =>
  form.questions.find((q) => q.key === key)?.options.find((o) => o.value === value)?.label;

/**
 * A saved project's intake: five questions whose answers set the project's risk level, the reviews they call for, and,
 * for a team admin, setting the level by hand with a reason the audit log keeps. A project never assessed shows the
 * questions; one assessed shows the result, and answering again replaces it.
 */
export function AssessmentTab({ projectId, projectName }: { projectId: string; projectName: string }) {
  const q = useRiskAssessment(projectId);
  const f = useRiskAssessmentForm();
  const [retaking, setRetaking] = React.useState(false);
  if (q.isPending || f.isPending) return <PageSkeleton statCards={0} tableRows={5} showToolbar={false} />;
  if (q.isError)
    return <QueryError what="this project’s assessment" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} testId="risk-assessment-error" />;
  if (f.isError)
    return <QueryError what="the assessment questions" error={f.error} onRetry={() => void f.refetch()} retrying={f.isFetching} testId="risk-assessment-form-error" />;
  const a = q.data;
  const form = f.data;
  if (!a || retaking)
    return <Questions form={form} projectId={projectId} start={a?.answers} onDone={() => setRetaking(false)} onCancel={a ? () => setRetaking(false) : undefined} />;
  return <Result form={form} a={a} projectId={projectId} projectName={projectName} onRetake={() => setRetaking(true)} />;
}

function Questions({
  form,
  projectId,
  start,
  onDone,
  onCancel,
}: {
  form: RiskAssessmentForm;
  projectId: string;
  start?: Record<string, string>;
  onDone: () => void;
  onCancel?: () => void;
}) {
  const submit = useSubmitRiskAssessment(projectId);
  const [answers, setAnswers] = React.useState<Partial<RiskAssessmentAnswers>>((start ?? {}) as Partial<RiskAssessmentAnswers>);
  const assessmentId = React.useRef<string | null>(null);
  const complete = form.questions.every((x) => answers[x.key as Question]);
  const send = async () => {
    assessmentId.current ??= newAssessmentId();
    try {
      const saved = await submit.mutateAsync({ id: assessmentId.current, answers: answers as RiskAssessmentAnswers });
      assessmentId.current = null;
      toast.success(`Assessed: ${cap(saved.riskLevel)} risk`);
      onDone();
    } catch (e) {
      // SaveProblem shows why; the answers stay as they were. A first save that landed with other answers frees the
      // id, so the next Save sends these answers as a new assessment.
      if ((e as { code?: string }).code === 'already_created') assessmentId.current = null;
    }
  };
  return (
    <Card data-testid="risk-assessment-questions">
      <CardHeader>
        <CardTitle className="text-base font-medium">Assess this project</CardTitle>
        <CardDescription>Five questions. The answers set the project’s risk level and say which reviews it needs.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-6">
        {form.questions.map((x) => (
          <fieldset key={x.key} className="space-y-3" data-testid={`risk-question-${x.key}`}>
            <legend className="text-sm font-semibold">{x.label}</legend>
            <RadioGroup value={answers[x.key as Question] ?? ''} onValueChange={(v) => setAnswers((a) => ({ ...a, [x.key]: v }))} className="gap-2">
              {x.options.map(({ value, label: words }) => (
                <div key={value} className="flex items-center gap-2">
                  <RadioGroupItem value={value} id={`risk-${x.key}-${value}`} data-testid={`risk-answer-${x.key}-${value}`} />
                  <Label htmlFor={`risk-${x.key}-${value}`} className="font-normal">
                    {words}
                  </Label>
                </div>
              ))}
            </RadioGroup>
          </fieldset>
        ))}
        <SaveProblem error={submit.error} />
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:items-center sm:justify-end">
          {!complete && (
            <p className="text-sm text-muted-foreground sm:mr-auto" data-testid="risk-assessment-missing">
              Answer every question to save.
            </p>
          )}
          {onCancel && (
            <Button variant="outline" onClick={onCancel} title="Keep the saved answers" data-testid="risk-assessment-cancel">
              Cancel
            </Button>
          )}
          <LoadingButton onClick={() => void send()} disabled={!complete} isLoading={submit.isPending} loadingText="Saving" data-testid="risk-assessment-save">
            Save assessment
          </LoadingButton>
        </div>
      </CardContent>
    </Card>
  );
}

function Result({
  form,
  a,
  projectId,
  projectName,
  onRetake,
}: {
  form: RiskAssessmentForm;
  a: RiskAssessment;
  projectId: string;
  projectName: string;
  onRetake: () => void;
}) {
  const isAdmin = useCan('team', 'manage') === true;
  const [setting, setSetting] = React.useState(false);
  const manual = a.levelSource === 'manual';
  return (
    <div className="space-y-6" data-testid="risk-assessment-result">
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 space-y-1">
            <CardTitle className="flex items-center gap-2 text-base font-medium">
              <ClipboardCheck className="size-4 text-muted-foreground" aria-hidden /> Risk level
            </CardTitle>
            <CardDescription data-testid="risk-assessment-summary">
              {manual
                ? `Set by hand. The assessment gave ${cap(a.riskLevel)} (${a.points} points).`
                : `From the assessment: ${a.points} points, saved ${new Date(a.createdAt).toLocaleDateString()}.`}
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span data-testid="risk-assessment-level">
              <ProjectLevelBadge level={a.projectLevel} />
            </span>
            <Button variant="outline" onClick={onRetake} data-testid="risk-assessment-retake">
              Answer again
            </Button>
            {isAdmin && (
              <Button variant="outline" onClick={() => setSetting(true)} data-testid="risk-level-set-open">
                <PencilLine className="size-4" aria-hidden /> Set level
              </Button>
            )}
          </div>
        </CardHeader>
        {manual && a.levelReason && (
          <CardContent>
            <p className="text-sm" data-testid="risk-level-reason">
              <span className="text-muted-foreground">Reason: </span>
              {a.levelReason}
            </p>
          </CardContent>
        )}
      </Card>
      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Reviews it needs</CardTitle>
        </CardHeader>
        <CardContent>
          {a.reviews.length === 0 ? (
            <p className="text-sm text-muted-foreground" data-testid="risk-reviews-none">
              None. The answers call for no privacy or vendor review.
            </p>
          ) : (
            <ul className="space-y-2" data-testid="risk-reviews">
              {a.reviews.map((r) => (
                <li key={r.id ?? r.kind} className="flex items-center justify-between gap-2 text-sm">
                  {REVIEW_WORDS[r.kind]}
                  <Badge variant="outline">{REVIEW_STATUS_WORDS[r.status]}</Badge>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Answers</CardTitle>
        </CardHeader>
        <CardContent>
          <dl className="space-y-3" data-testid="risk-assessment-answers">
            {form.questions.map((x) => (
              <div key={x.key} className="min-w-0">
                <dt className="text-xs text-muted-foreground">{x.label}</dt>
                <dd className="text-sm">{optionWords(form, x.key, a.answers[x.key as Question]) ?? '-'}</dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>
      {isAdmin && (
        <SetLevelDialog
          open={setting}
          onOpenChange={setSetting}
          levels={form.levels.map((l) => l.value)}
          projectId={projectId}
          projectName={projectName}
          current={a.projectLevel}
        />
      )}
    </div>
  );
}

function SetLevelDialog({
  open,
  onOpenChange,
  levels,
  projectId,
  projectName,
  current,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  levels: RiskLevel[];
  projectId: string;
  projectName: string;
  current: RiskLevel | null;
}) {
  const set = useSetRiskLevel(projectId);
  const [level, setLevel] = React.useState<RiskLevel>(current ?? 'medium');
  const [reason, setReason] = React.useState('');
  const blank = reason.trim().length === 0;
  const save = async () => {
    try {
      const done = await set.mutateAsync({ riskLevel: level, reason: reason.trim() });
      toast.success(`${projectName} is now ${cap(done.riskLevel)} risk`);
      setReason('');
      onOpenChange(false);
    } catch {
      // SaveProblem shows why; the dialog stays open.
    }
  };
  return (
    <DialogShell
      open={open}
      onOpenChange={(o) => !set.isPending && onOpenChange(o)}
      size="sm"
      title="Set the risk level by hand"
      description="This replaces the level the assessment gave. The reason is kept in the audit log."
      onSubmit={() => !blank && void save()}
      footer={
        <>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={set.isPending}>
            Cancel
          </Button>
          <LoadingButton type="submit" disabled={blank} isLoading={set.isPending} loadingText="Saving" data-testid="risk-level-set-save">
            Set level
          </LoadingButton>
        </>
      }
    >
      <div className="space-y-4">
        <fieldset className="space-y-3">
          <legend className="text-sm font-semibold">Level</legend>
          <RadioGroup value={level} onValueChange={(v) => setLevel(v as RiskLevel)} className="gap-2">
            {levels.map((l) => (
              <div key={l} className="flex items-center gap-2">
                <RadioGroupItem value={l} id={`risk-level-${l}`} data-testid={`risk-level-${l}`} />
                <Label htmlFor={`risk-level-${l}`} className="font-normal">
                  <RiskBadge risk={l} />
                </Label>
              </div>
            ))}
          </RadioGroup>
        </fieldset>
        <FormField id="risk-level-reason" label="Reason" hint="Why the assessment’s level does not fit. Up to 500 characters.">
          <Textarea
            id="risk-level-reason"
            value={reason}
            maxLength={500}
            onChange={(e) => setReason(e.target.value)}
            className="focus-visible:ring-inset"
            data-testid="risk-level-reason-input"
          />
        </FormField>
        <SaveProblem error={set.error} />
      </div>
    </DialogShell>
  );
}
