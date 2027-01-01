import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { JOB_SINCE, type JobSince } from '@/lib/jobs';

/** The two filters the list's route takes beside state, kind and search: whose jobs, and how old a finished one may be. */
export function JobFilters({
  everyTeam,
  onEveryTeamChange,
  since,
  onSinceChange,
}: {
  /** Undefined for a person who may not list every team's jobs: no team control is drawn. */
  everyTeam: boolean | undefined;
  onEveryTeamChange: (everyTeam: boolean) => void;
  since: JobSince;
  onSinceChange: (since: JobSince) => void;
}) {
  return (
    <>
      {everyTeam !== undefined && (
        <Select value={everyTeam ? 'all' : 'mine'} onValueChange={(v) => onEveryTeamChange(v === 'all')}>
          <SelectTrigger size="sm" className="bg-card" aria-label="Team" data-testid="jobs-team">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="mine">This team</SelectItem>
            <SelectItem value="all">All teams</SelectItem>
          </SelectContent>
        </Select>
      )}
      <Select value={since} onValueChange={(v) => onSinceChange(v as JobSince)}>
        <SelectTrigger size="sm" className="bg-card" aria-label="Time" data-testid="jobs-since">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {(Object.keys(JOB_SINCE) as JobSince[]).map((k) => (
            <SelectItem key={k} value={k}>
              {JOB_SINCE[k]}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </>
  );
}
