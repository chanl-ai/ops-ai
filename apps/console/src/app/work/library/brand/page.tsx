'use client';

import * as React from 'react';
import { Palette, SearchX } from 'lucide-react';

import { PagePreview } from '@/components/documents/page-preview';
import { ChoiceField, ColourField } from '@/components/documents/theme-fields';
import { ZoneTyping, type ZoneBox } from '@/components/documents/zone-typing';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { FileUpload, type UploadItem, uploadsReady } from '@/components/shared/file-upload';
import { FormField } from '@/components/shared/form-field';
import { LeaveGuard } from '@/components/shared/leave-guard';
import { PageSaveActions } from '@/components/shared/page-save-actions';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { NoAccess, QueryError } from '@/components/shared/query-states';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useFilePreviewUrl } from '@/hooks/extraction-queries';
import { useCan } from '@/hooks/me-queries';
import { isMocked, isOffered, useBrand, useSaveBrand } from '@/hooks/written-queries';
import { relativeTime } from '@/lib/format';
import { LIBRARY } from '@/lib/nav';
import type { PageZones, Piece, Zone } from '@/lib/types/written';
import { NO_FACTS } from '@/lib/written/facts';
import { arrived, type BrandForm, brandNotSaved, edited, heldOf, type HeldBrand, isChanged, refused, sendOf } from '@/lib/written/brand-form';
import { FONTS, hardToRead, hexOf, SIZES } from '@/lib/written/theme-form';
import { PLAIN, themeVars, type Look } from '@/lib/written/theme';

const BACK = { label: 'Back to Library', href: '/work/library' };
/** What a field in a header or footer reads as here, where there is no document. */
const SAMPLE = { date: 'Today', title: 'Document title', version: '1' };
const PIECES: Piece[] = [
  { kind: 'heading', level: 1, text: 'A heading' },
  { kind: 'text', text: 'Body text as your documents will show it.' },
  { kind: 'table', columns: ['Item', 'Amount'], rows: [['First', '12'], ['Second', '7']] },
];
const nothing = () => {};

/** One logo: the picture that is chosen, or the box to choose one. */
function LogoField({ id, label, hint, fileId, disabled, error, onBrand, onChange }: { id: string; label: string; hint?: string; fileId: string | null; disabled: boolean; error?: string; /** The colour behind the logo drawn on the brand colour. */ onBrand?: string; onChange: (fileId: string | null) => void }) {
  const { url } = useFilePreviewUrl(fileId ?? '', !!fileId);
  const taken = (items: UploadItem[]) => uploadsReady(items) && items[0]?.fileId && onChange(items[0].fileId);
  return (
    <FormField id={id} label={label} hint={hint} error={error}>
      {fileId ? (
        <div className="space-y-2" data-testid={`${id}-chosen`}>
          <div className="flex h-24 items-center justify-center rounded-md border bg-card p-3" style={onBrand ? { backgroundColor: onBrand } : undefined}>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            {url ? <img src={url} alt={label} className="max-h-full max-w-full object-contain" /> : <span className="text-xs text-muted-foreground">Picture chosen</span>}
          </div>
          {!disabled && (
            <Button type="button" variant="outline" size="sm" onClick={() => onChange(null)} data-testid={`${id}-remove`}>
              Remove
            </Button>
          )}
        </div>
      ) : disabled ? (
        <p className="flex h-24 items-center justify-center rounded-md border border-dashed text-sm text-muted-foreground">No logo</p>
      ) : (
        <FileUpload id={id} purpose="written_picture" types={['png', 'jpg', 'jpeg']} title="Choose a picture or drop it here" onChange={taken} testId={`${id}-upload`} />
      )}
    </FormField>
  );
}

const pictureIn = (zone?: Zone) => zone && [zone.left, zone.center, zone.right].flat(2).find((run) => run.kind === 'image')?.fileId;

/** Addresses the browser can draw for the pictures of the header and the footer, one in each. */
function usePictures(header?: Zone, footer?: Zone): Record<string, string> {
  const ids = [pictureIn(header), pictureIn(footer)];
  const urls = [useFilePreviewUrl(ids[0] ?? '', !!ids[0]).url, useFilePreviewUrl(ids[1] ?? '', !!ids[1]).url];
  return Object.fromEntries(ids.flatMap((id, i) => (id && urls[i] ? [[id, urls[i]!]] : [])));
}

/** The team's logo, colours, fonts, header and footer. New documents start with them. */
export default function BrandPage() {
  const canView = useCan(LIBRARY.area, LIBRARY.action);
  const query = useBrand(canView === true);
  const save = useSaveBrand();
  const [held, setHeld] = React.useState<HeldBrand | null>(null);
  // Counts the times the form was filled anew, which is when the header and footer boxes are drawn again.
  const [round, setRound] = React.useState(0);
  const [problem, setProblem] = React.useState<{ why?: string; field?: keyof BrandForm }>({});
  const boxes = { header: React.useRef<ZoneBox>(null), footer: React.useRef<ZoneBox>(null) };
  const offered = isOffered('brand');
  const images = usePictures(held?.form.header, held?.form.footer);

  React.useEffect(() => {
    const data = query.data;
    if (!data) return;
    setHeld((now) => (now ? arrived(now, data) : heldOf(data)));
  }, [query.data]);

  const fill = (next: HeldBrand) => {
    setHeld(next);
    setProblem({});
    setRound((n) => n + 1);
  };
  const set = (part: Partial<BrandForm>) => {
    setHeld((now) => now && edited(now, part));
    setProblem({});
  };
  const send = (overTheirs: boolean) => {
    const input = held && sendOf(held, { overTheirs });
    if (!input) return;
    setProblem({});
    save.mutate(input, {
      onSuccess: (saved) => fill(heldOf(saved)),
      onError: async (error) => {
        const said = brandNotSaved(error);
        if (!said.conflict) return setProblem(said);
        const { data } = await query.refetch();
        if (data) setHeld((now) => now && refused(now, data));
        else setProblem({ why: 'Someone else saved the brand, and theirs could not be read. Try again.' });
      },
    });
  };

  const form = held?.form;
  const can = !!held?.from.can.edit;
  const dirty = !!held && isChanged(held);
  const colour = (value: string, fallback: string) => hexOf(value) ?? fallback;
  const look: Look | null = form
    ? {
        headingFont: form.headingFont,
        textFont: form.textFont,
        textSize: form.textSize,
        chart: form.chart.map((c) => colour(c, PLAIN.colors.brand)),
        colors: { ...PLAIN.colors, brand: colour(form.brand, PLAIN.colors.brand), accent: colour(form.accent, PLAIN.colors.accent), text: colour(form.text, PLAIN.colors.text) },
      }
    : null;
  const zones: PageZones | null = form ? { header: form.header, footer: form.footer, firstHeader: form.header, firstFooter: form.footer, differentFirstPage: false } : null;

  const zoneBox = (name: 'header' | 'footer', zone: Zone) => (
    <FormField id={`brand-${name}`} label={name === 'header' ? 'Header' : 'Footer'} error={problem.field === name ? problem.why : undefined}>
      {/* `data-look` and the look's values, so the box is drawn in the brand's fonts as a sheet would be. */}
      <div data-look="" className="light-page overflow-hidden rounded-md border bg-(--doc-paper) text-(--doc-text)" style={look ? themeVars(look) : undefined}>
        {/* Page 2, so "Different first page" is not offered: a team sets one header and one footer. */}
        <ZoneTyping key={`${name}-${round}-${held?.from.version}-${can}`} name={name} edge={name} page={2} pages={6} zone={zone} differentFirstPage={false} values={SAMPLE} images={images} facts={NO_FACTS} room={{ textMm: 160, tallMm: 99 }} adding={false} at={null} box={boxes[name]}pictures={false} readOnly={!can} onChange={(change) => change[name] && set({ [name]: change[name] })} onClose={nothing} onRemoved={() => setRound((n) => n + 1)} onEditor={nothing} />
      </div>
    </FormField>
  );

  return (
    <PageLayout
      icon={Palette}
      title="Brand"
      description="How your team’s documents and slides look."
      backHref={BACK.href}
      badge={isMocked('brand') ? <Badge variant="outline">Mocked</Badge> : undefined}
      actions={
        offered && held && can ? (
          <PageSaveActions dirty={dirty} saving={save.isPending} invalid={!sendOf(held)} onSave={() => send(false)} onDiscard={() => fill(heldOf(held.theirs ?? held.from))} testId="brand-save" />
        ) : undefined
      }
    >
      <LeaveGuard unsaved={dirty} />
      {!offered ? (
        <EmptyState icon={SearchX} title="Not found" description="A team brand cannot be set here yet." action={BACK} />
      ) : canView === false ? (
        <NoAccess what="the library" needs={LIBRARY} />
      ) : query.isError && !query.data ? (
        <QueryError what="the brand" onRetry={() => void query.refetch()} retrying={query.isFetching} error={query.error} back={BACK} />
      ) : !held || !form || !zones ? (
        <div role="status" aria-label="Loading the brand">
          <PageSkeleton statCards={0} tableRows={6} />
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,22rem)]">
          <div className="min-w-0 space-y-6">
            {!can && (
              <Alert data-testid="brand-view-only">
                <AlertTitle>View only</AlertTitle>
                <AlertDescription>Your role can’t change the team’s brand.</AlertDescription>
              </Alert>
            )}
            {can && held.from.version === null && !dirty && (
              <Alert data-testid="brand-none">
                <AlertTitle>No brand yet</AlertTitle>
                <AlertDescription>New documents use the standard look shown here. Add your logo and colours, then save.</AlertDescription>
              </Alert>
            )}
            {held.theirs && (
              <Alert variant="destructive" data-testid="brand-conflict">
                <AlertTitle>Someone else saved the brand</AlertTitle>
                <AlertDescription className="space-y-2">
                  <p>
                    {held.theirs.savedBy ? `${held.theirs.savedBy} saved it${held.theirs.savedAt ? ` ${relativeTime(held.theirs.savedAt)}` : ''}. ` : ''}
                    Your changes are still here. Loading theirs drops them. Saving yours replaces theirs.
                  </p>
                  <div className="flex flex-wrap gap-2">
                    <Button type="button" variant="outline" size="sm" disabled={save.isPending} onClick={() => fill(heldOf(held.theirs!))} data-testid="brand-load-theirs">
                      Load theirs
                    </Button>
                    <Button type="button" variant="outline" size="sm" disabled={save.isPending} onClick={() => send(true)} data-testid="brand-save-over">
                      Save mine
                    </Button>
                  </div>
                </AlertDescription>
              </Alert>
            )}
            {problem.why && !problem.field && (
              <Alert variant="destructive" data-testid="brand-not-saved">
                <AlertDescription>{problem.why}</AlertDescription>
              </Alert>
            )}

            <fieldset className="min-w-0 space-y-3">
              <legend className="text-sm font-semibold">Logos</legend>
              <div className="grid gap-4 sm:grid-cols-2">
                <LogoField id="brand-logo" label="For light backgrounds" fileId={form.logoFileId} disabled={!can} error={problem.field === 'logoFileId' ? problem.why : undefined} onChange={(logoFileId) => set({ logoFileId })} />
                <LogoField id="brand-logo-on" label="For the brand colour" hint="Used on the cover and the title slide." fileId={form.logoOnBrandFileId} disabled={!can} error={problem.field === 'logoOnBrandFileId' ? problem.why : undefined} onBrand={`#${look!.colors.brand}`} onChange={(logoOnBrandFileId) => set({ logoOnBrandFileId })} />
              </div>
            </fieldset>

            <fieldset className="min-w-0 space-y-3">
              <legend className="text-sm font-semibold">Colours</legend>
              <div className="grid gap-4 sm:grid-cols-2">
                <ColourField id="brand-colour" label="Brand" value={form.brand} disabled={!can} error={problem.field === 'brand' ? problem.why : undefined} onChange={(brand) => set({ brand })} />
                <ColourField id="brand-accent" label="Accent" value={form.accent} disabled={!can} error={problem.field === 'accent' ? problem.why : undefined} onChange={(accent) => set({ accent })} />
                <ColourField id="brand-text" label="Text" value={form.text} disabled={!can} error={problem.field === 'text' ? problem.why : undefined} onChange={(text) => set({ text })} />
                {form.chart.map((value, i) => (
                  <ColourField key={i} id={`brand-chart-${i}`} label={`Chart ${i + 1}`} value={value} disabled={!can} onChange={(next) => set({ chart: form.chart.map((c, n) => (n === i ? next : c)) })} />
                ))}
              </div>
              {problem.field === 'chart' && <p className="text-sm text-destructive-text" role="alert">{problem.why}</p>}
              {hexOf(form.text) && hardToRead(form.text) &&<p className="text-xs text-muted-foreground" data-testid="brand-hard-to-read">Text in this colour is hard to read.</p>}
            </fieldset>

            <fieldset className="min-w-0 space-y-3">
              <legend className="text-sm font-semibold">Fonts</legend>
              <div className="grid gap-4 sm:grid-cols-3">
                <ChoiceField id="brand-heading-font" label="Headings" value={form.headingFont} options={FONTS} disabled={!can} onChange={(headingFont) => set({ headingFont })} />
                <ChoiceField id="brand-text-font" label="Body text" value={form.textFont} options={FONTS} disabled={!can} onChange={(textFont) => set({ textFont })} />
                <ChoiceField id="brand-size" label="Text size" value={String(form.textSize)} options={[...new Set([...SIZES, form.textSize])].sort((a, b) => a - b).map(String)} disabled={!can} onChange={(size) => set({ textSize: Number(size) })} />
              </div>
            </fieldset>

            <fieldset className="min-w-0 space-y-3">
              <legend className="text-sm font-semibold">Header and footer</legend>
              {zoneBox('header', form.header)}
              {zoneBox('footer', form.footer)}
            </fieldset>
          </div>

          <aside className="space-y-2 lg:sticky lg:top-4 lg:self-start" aria-label="Preview">
            <h2 className="text-sm font-semibold">Preview</h2>
            <div className="h-80" data-look="" data-testid="brand-preview">
              <PagePreview title="A heading" pieces={PIECES} theme={look} zones={{ zones, values: SAMPLE, images, typing: false }} />
            </div>
          </aside>
        </div>
      )}
    </PageLayout>
  );
}
