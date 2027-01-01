import { Badge } from '@/components/ui/badge';
import { type Job, jobStateLabel, type JobState } from '@/lib/jobs';
import { cn } from '@/lib/utils';

const TONE: Record<JobState, string> = {
  waiting: 'border-warning/40 bg-warning/10 text-warning-text',
  running: '',
  done: 'border-success/40 bg-success/10 text-success-text',
  failed: 'border-destructive/40 bg-destructive/10 text-destructive-text',
  stuck: 'border-destructive/40 bg-destructive/10 text-destructive-text',
  cancelled: 'text-muted-foreground',
};

export function JobStateBadge({ job }: { job: Job }) {
  return (
    <Badge variant="outline" className={cn('font-normal', TONE[job.state])} data-testid="job-state">
      {jobStateLabel(job)}
    </Badge>
  );
}
