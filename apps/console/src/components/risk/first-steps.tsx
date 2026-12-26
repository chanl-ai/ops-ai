'use client';

import Link from 'next/link';
import { CheckCircle2, Circle } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from '@/components/ui/item';
import { useRiskBusinessLines, useRiskCorpus } from '@/hooks/risk-queries';
import { plural } from '@/lib/format';

const SETTINGS = '/settings/team/risk';

/**
 * A team with no saved project sees its first three steps in order, in place of tiles and charts that would all read
 * zero: the Policy library that Ask reads, business lines to file projects under (optional), then the first project.
 * Each step says whether it is done, from the same reads its own page uses.
 */
export function RiskFirstSteps({ onNewProject }: { onNewProject?: () => void }) {
  const library = useRiskCorpus();
  const lines = useRiskBusinessLines();
  const libraryDone = library.data?.state === 'ready';
  const linesDone = lines.known && lines.lines.length > 0;
  const steps = [
    {
      id: 'library',
      done: libraryDone,
      title: libraryDone ? 'Policy library made' : 'Make the Policy library',
      description: libraryDone ? `${plural(library.data?.documents ?? 0, 'document')}. Ask reads them.` : 'The team’s own policies and standards. Make it once, then add your documents.',
      action: <Button asChild size="sm" variant={libraryDone ? 'outline' : 'default'}><Link href="/risk/library">{libraryDone ? 'Open library' : 'Make library'}</Link></Button>,
    },
    {
      id: 'lines',
      done: linesDone,
      title: 'Name your business lines (optional)',
      description: linesDone ? `Done · ${lines.lines.join(', ')}` : 'Projects are filed and counted under them.',
      action: <Button asChild size="sm" variant="outline"><Link href={SETTINGS}>{linesDone ? 'Change' : 'Add'}</Link></Button>,
    },
    {
      id: 'project',
      done: false,
      title: 'Create the first project',
      description: 'One for each agent, workflow, outside system, vendor feature or model the second line reviews.',
      action: onNewProject ? <Button size="sm" onClick={onNewProject} data-testid="risk-first-steps-new-project">New project</Button> : null,
    },
  ];
  return (
    <Card data-testid="risk-first-steps">
      <CardHeader>
        <CardTitle className="text-base font-medium">Start here</CardTitle>
        <CardDescription>Three steps. Numbers and charts appear once the first project exists.</CardDescription>
      </CardHeader>
      <CardContent>
        <ItemGroup className="gap-2">
          {steps.map((s, i) => (
            <Item key={s.id} variant="outline" data-testid={`risk-first-step-${s.id}`} data-done={s.done}>
              <ItemMedia>{s.done ? <CheckCircle2 className="size-5 text-success-text" aria-label="Done" /> : <Circle className="size-5 text-muted-foreground" aria-label="Not done" />}</ItemMedia>
              <ItemContent>
                <ItemTitle>
                  <span className="tabular-nums text-muted-foreground">{i + 1}.</span> {s.title}
                </ItemTitle>
                <ItemDescription>{s.description}</ItemDescription>
              </ItemContent>
              {s.action && <ItemActions>{s.action}</ItemActions>}
            </Item>
          ))}
        </ItemGroup>
      </CardContent>
    </Card>
  );
}
