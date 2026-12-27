'use client';

import * as React from 'react';
import { useRouter } from 'next/navigation';
import { Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { useCan } from '@/hooks/me-queries';
import { useDeleteRiskProject } from '@/hooks/risk-queries';
import { ApiError } from '@/lib/api/contract';

/**
 * Delete on a saved project's page, for a team admin only (the route needs team.manage). The project and its documents
 * in Knowledge go together; the confirm names the project, and a delete that fails says why and leaves the page as it was.
 */
export function DeleteProjectButton({ projectId, name }: { projectId: string; name: string }) {
  const router = useRouter();
  const canDelete = useCan('team', 'manage') === true;
  const remove = useDeleteRiskProject();
  const [open, setOpen] = React.useState(false);
  if (!canDelete) return null;
  const confirm = async () => {
    try {
      await remove.mutateAsync(projectId);
      setOpen(false);
      toast.success(`Deleted ${name}`);
      router.push('/risk');
    } catch (e) {
      toast.error(e instanceof ApiError && e.message ? e.message : 'The project was not deleted. Try again.');
    }
  };
  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)} data-testid="risk-project-delete">
        <Trash2 className="size-4" aria-hidden /> Delete
      </Button>
      <DeleteDialog
        open={open}
        onOpenChange={(o) => !remove.isPending && setOpen(o)}
        entityType="project"
        entityName={name}
        description={`${name} and its documents in Knowledge are deleted for everyone in this team.`}
        cancelText="Keep project"
        confirmText="Delete project"
        onConfirm={confirm}
        isLoading={remove.isPending}
        testIdPrefix="risk-project"
      />
    </>
  );
}
