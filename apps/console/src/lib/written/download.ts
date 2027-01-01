/** Which file a press on Download gives: one already on its way, or a new one. */
import type { ExportFormat, ExportJob } from '@/lib/types/written';

/** Reasons that asking again cannot change. */
const FINAL = new Set(['item_too_large', 'not_in_team', 'scan_failed', 'forbidden', 'pdf_failed']);
export const mayRetry = (code: string | null | undefined) => !FINAL.has(code ?? '');
export const busy = (status: ExportJob['status'] | undefined) => status === 'preparing' || status === 'checking';

/**
 * The job to follow instead of making a file, from the route's list, newest first. A finished file is made anew: it
 * holds the date and the look of the day it was made.
 */
export function underWay<T extends Pick<ExportJob, 'format' | 'status' | 'newerExists' | 'error'>>(jobs: T[], format: ExportFormat): T | null {
  const last = jobs.find((job) => job.format === format);
  if (!last || last.newerExists) return null;
  return busy(last.status) || (last.status === 'failed' && !mayRetry(last.error?.code)) ? last : null;
}
