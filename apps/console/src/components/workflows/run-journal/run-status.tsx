import { Badge } from '@/components/ui/badge';
import { cn } from '@/lib/utils';

const TONE: Record<string, string> = {
  succeeded: 'border-success/40 bg-success/10 text-success-text',
  ok: 'border-success/40 bg-success/10 text-success-text',
  failed: 'border-destructive/40 bg-destructive/10 text-destructive-text',
  error: 'border-destructive/40 bg-destructive/10 text-destructive-text',
  waiting: 'border-warning/40 bg-warning/10 text-warning-text',
  stuck: 'border-warning/40 bg-warning/10 text-warning-text',
  cancelled: 'border-border bg-muted text-muted-foreground',
  withdrawn: 'border-border bg-muted text-muted-foreground',
};

/** A run's or a step's status as the runner reports it; unknown statuses show as they come. `label` words it for a
 * reader who needs more than the status, in the status's colour. */
export function RunStatus({ status, label, testId }: { status: string; label?: string; testId?: string }) {
  return (
    <Badge variant="outline" className={cn('font-normal', !label && 'capitalize', TONE[status])} data-testid={testId}>
      {label ?? status.replace(/_/g, ' ')}
    </Badge>
  );
}
