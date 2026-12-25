import type { Job, JobsPage, JobsQuery, JobTotals } from '@/lib/jobs';

/** Background jobs of every service, joined by platform-service (/v1/jobs). */
export interface JobsApi {
  list(query: JobsQuery): Promise<JobsPage>;
  /** The acting team's running, stuck and lately failed jobs. */
  counts(): Promise<JobTotals>;
  get(id: string): Promise<Job>;
  /** Tries a failed or stuck job again and answers it as it is now. */
  retry(id: string): Promise<Job>;
  /** Stops a job that has not ended and answers it as it is now. */
  cancel(id: string): Promise<Job>;
}
