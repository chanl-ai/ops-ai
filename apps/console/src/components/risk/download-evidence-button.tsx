'use client';

import { Download } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { useNavAllows } from '@/hooks/me-queries';
import { useDownloadRiskEvidence } from '@/hooks/risk-queries';
import { AUDIT_LOG } from '@/lib/nav';
import { plural } from '@/lib/format';

/** Downloads one project's evidence file. Shown only to someone who may open the Audit log, as the route requires. */
export function DownloadEvidenceButton({ projectId }: { projectId: string }) {
  const may = useNavAllows()(AUDIT_LOG);
  const download = useDownloadRiskEvidence();
  if (may !== true) return null;

  const save = async () => {
    try {
      const { file, url, name } = await download.mutateAsync(projectId);
      const a = document.createElement('a');
      a.href = url;
      a.download = name;
      a.click();
      // The link is the page's own copy of the bytes; it is let go once the browser has taken the download.
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      const docs = file.counts.documents === null ? 'no documents list' : plural(file.counts.documents, 'document', 'documents');
      toast.success(`Downloaded ${name}`, {
        description: `${plural(file.counts.auditEntries, 'audit entry', 'audit entries')}, ${docs}`,
      });
    } catch (e) {
      toast.error('Couldn’t download the evidence', { description: (e as Error).message });
    }
  };

  return (
    <Button
      variant="outline"
      onClick={save}
      disabled={download.isPending}
      title="Download this project’s evidence file"
      aria-label="Download evidence"
      data-testid="risk-download-evidence"
    >
      <Download className="size-4" aria-hidden />
      <span className="hidden sm:inline">Download evidence</span>
    </Button>
  );
}
