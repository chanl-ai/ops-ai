"use client";

import * as React from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { FileText, Pencil } from "lucide-react";

import { FieldsTable } from "@/components/document-types/fields-table";
import { InstructionsPanel } from "@/components/document-types/instructions-panel";
import { SamplesPanel } from "@/components/document-types/samples-panel";
import { TestsPanel } from "@/components/document-types/tests-panel";
import { TypeNotShown } from "@/components/document-types/type-not-shown";
import { PageLayout } from "@/components/page-layout";
import { LockNote } from "@/components/shared/locked-reason";
import { PageSkeleton } from "@/components/shared/page-skeleton";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useDocumentType } from "@/hooks/document-type-queries";
import { useTabParam } from "@/hooks/use-tab-param";
import { useTeam } from "@/hooks/use-team";
import type { DocumentType } from "@/lib/types/document-types";

const TABS = ["fields", "instructions", "samples", "tests"] as const;

export default function DocumentTypePage() {
  const { id } = useParams<{ id: string }>();
  const query = useDocumentType(id);
  if (query.isPending)
    return (
      <PageLayout icon={FileText} title="Document type" backHref="/data/document-types">
        <PageSkeleton statCards={0} viewTabs={4} showToolbar={false} tableRows={7} />
      </PageLayout>
    );
  if (query.isError) return <TypeNotShown query={query} />;
  return <DocumentTypeView type={query.data} />;
}

function DocumentTypeView({ type }: { type: DocumentType }) {
  const [tab, setTab] = useTabParam(TABS, "fields");
  const [picked, setPicked] = React.useState<number | null>(null);
  const { team } = useTeam();
  const latest = type.versions[0];
  const shown = type.versions.find((v) => v.version === picked) ?? latest;

  return (
    <PageLayout
      icon={FileText}
      title={type.name}
      description={type.description ?? `Owned by ${type.team}`}
      backHref="/data/document-types"
      tabs={
        <Tabs
          value={tab}
          onValueChange={(t) => setTab(t as (typeof TABS)[number])}
        >
          <TabsList>
            <TabsTrigger value="fields">Fields</TabsTrigger>
            <TabsTrigger value="instructions" data-testid="instructions-tab">
              Instructions
            </TabsTrigger>
            <TabsTrigger value="samples" data-testid="samples-tab">
              Samples · {type.samples.length}
            </TabsTrigger>
            <TabsTrigger value="tests" data-testid="tests-tab">
              Tests
            </TabsTrigger>
          </TabsList>
        </Tabs>
      }
      actions={
        <>
          <Select
            value={String(shown.version)}
            onValueChange={(v) => setPicked(Number(v))}
          >
            <SelectTrigger
              aria-label="Version"
              className="min-w-40"
              data-testid="version-picker"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent align="end">
              {type.versions.map((v) => (
                <SelectItem key={v.version} value={String(v.version)}>
                  v{v.version}
                  {v.version === latest.version ? " · newest" : ""}
                  {v.note ? ` · ${v.note}` : ""}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {type.canEdit && (
            <Button asChild>
              <Link
                href={`/data/document-types/${type.id}/edit?version=${shown.version}`}
                data-testid="edit-type"
              >
                <Pencil className="size-4" /> Edit
              </Link>
            </Button>
          )}
        </>
      }
    >
      {type.canEdit ? (
        <p className="text-sm text-muted-foreground" data-testid="who-may-change">
          Any role in {team?.name ?? "this team"} that may edit documents can change this type.
          Viewers can too, unless an admin turns it off.
        </p>
      ) : (
        <LockNote area="documents" action="edit" />
      )}
      {tab === "samples" ? (
        <SamplesPanel type={type} latest={latest} />
      ) : tab === "tests" ? (
        <TestsPanel type={type} version={shown} />
      ) : tab === "instructions" ? (
        <InstructionsPanel type={type} version={shown} />
      ) : (
        <FieldsTable fields={shown.fields} />
      )}
    </PageLayout>
  );
}
