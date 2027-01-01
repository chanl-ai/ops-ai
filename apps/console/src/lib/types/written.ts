/**
 * A written item (files-service, `/v1/files/written`): a list of pieces, each with an id the server gave and that lasts.
 * The shapes come from the SDK's operations, so a route change shows here as a type error.
 */
import type { OpsAI } from '@chanl-ai/ops-ai';

type Files = OpsAI['raw']['files'];
type Answer<K extends keyof Files> = Awaited<ReturnType<Files[K]>>;

export type WrittenKind = 'document' | 'deck' | 'sheet';

/** Downloads of a document (documents-service, `/v1/written/{id}/exports`). */
type Documents = OpsAI['raw']['documents'];
export type ExportChoices = Awaited<ReturnType<Documents['written_list_exports']>>;
export type ExportJob = Awaited<ReturnType<Documents['written_get_export']>>;
export type ExportFormat = ExportJob['format'];

export const CHART_TYPES = ['bar', 'line', 'pie'] as const;
export type ChartType = (typeof CHART_TYPES)[number];

type SdkRecord = Answer<'files_get_written'>;
/** The kinds a document holds; slides and sheets are not drawn yet. */
type SdkPiece = Exclude<SdkRecord['pieces'][number], { kind: 'shape' | 'slide' | 'sheet' }>;
/** What the server keeps beside a piece's own words. The editor sends none of it back. */
type Kept = 'attrs' | 'origin' | 'toConfirm' | 'title' | 'sourceNote' | 'unit' | 'target';
/** A cover needs its title only, so its other fields may be left out. */
type Typed<P> = P extends { kind: 'cover'; title: string }
  ? Pick<P, 'kind' | 'title'> & Partial<Omit<P, 'id' | 'kind' | Kept>>
  : P extends unknown
    ? Omit<P, 'id' | Kept> & Partial<Pick<P, Extract<keyof P, Kept>>>
    : never;

/** Text may hold bold, italic and links as simple Markdown (lib/written/inline.ts); anything else in it is plain text. */
export type Piece = Typed<SdkPiece>;

export type ChartPiece = Extract<Piece, { kind: 'chart' }>;
export type ImagePiece = Extract<Piece, { kind: 'image' }>;
export type StoredPiece = Piece & { id: string };

/** A slide: a layout, and what stands in its places. Each part names its place by `slot`. */
export interface SlidePiece {
  kind: 'slide';
  layout: string;
  elements: (Piece & { id?: string })[];
  notes?: string | null;
}
export type StoredSlide = Omit<SlidePiece, 'elements'> & { id: string; elements: StoredPiece[] };
/** The layouts a slide may have, each place in percent of the slide (documents-service, `/v1/written/layouts`). */
export type Layout = Awaited<ReturnType<Documents['written_list_layouts']>>['data'][number];
export type Slot = Layout['slots'][number];

export type EditOp =
  /**
   * `after` is a stored piece's id, or `start`. The piece joins the column that one is in; after a `columns` piece is
   * after all of it. `parent` and `column` go only with `start`, for the top of a column.
   */
  /** `ref` names new columns for this call only, so a `move` in it may put a stored part into them by `parent`. */
  | { op: 'insert'; after: string; piece: Piece; parent?: string; column?: number; ref?: string }
  | { op: 'replace'; id: string; piece: Piece }
  | { op: 'delete'; id: string }
  | { op: 'move'; id: string; after: string; parent?: string; column?: number }
  | { op: 'replaceText'; id: string; find: string; with: string }
  /** Only what is sent changes; `""` keeps the fact with no value. */
  | { op: 'setField'; name: string; value?: string; label?: string }
  /** A zone sent replaces it whole; an empty one clears it. */
  | { op: 'setPage'; page: Partial<PageZones> }
  /** Only the settings sent change; `null` takes the look away. */
  | { op: 'setTheme'; theme: ThemeChange | null };

/** What a deck's save sends. `after` is a slide's id or `start`; empty `notes` take a slide's notes away. */
export type DeckOp =
  | { op: 'insert'; after: string; piece: SlidePiece }
  | { op: 'replace'; id: string; piece: Piece | SlidePiece }
  | { op: 'delete'; id: string }
  | { op: 'move'; id: string; after: string }
  | { op: 'set'; id: string; notes: string };

/** Settings of a document's look. Fonts are names, colours six hex digits without `#`. */
export interface ThemeChange {
  headingFont?: string;
  textFont?: string;
  textSize?: number;
  colors?: { brand?: string; accent?: string; text?: string };
  chart?: string[];
}

/**
 * The page settings with the header and footer as typed. Written here until the SDK holds this shape; the console reads
 * and writes it only where `setZones` is offered (lib/api/written-contract.ts).
 */
export type PageSettings = Omit<SdkRecord['page'], keyof PageZones> & Omit<PageZones, 'firstHeader' | 'firstFooter'> & { firstHeader: Zone | null; firstFooter: Zone | null };

/** An item as its route answers it. */
export type WrittenRecord = Omit<SdkRecord, 'pieces' | 'page' | 'pageChoices'> & { pieces: StoredPiece[]; page: PageSettings; pageChoices: Omit<SdkRecord['pageChoices'], 'defaults'> & { defaults: PageSettings } };

/** A header or footer is three thirds of runs: words, a value filled in on each page, or a picture. */
export type ZoneField = 'pageNumber' | 'pageCount' | 'date' | 'title' | 'version';
export type Run = { kind: 'text'; text: string; bold?: boolean; italic?: boolean } | { kind: 'field'; field: ZoneField } | { kind: 'image'; fileId: string; widthMm: number; alt: string };
export type Line = Run[];
/** Three thirds of at most three lines, which a Word header can hold. */
export interface Zone {
  left: Line[];
  center: Line[];
  right: Line[];
}
export interface PageZones {
  header: Zone;
  footer: Zone;
  firstHeader: Zone;
  firstFooter: Zone;
  differentFirstPage: boolean;
}

/**
 * A team's brand, by the contract of `GET /v1/files/written/brand`, which no service serves yet. `version` is null
 * where the team has none, and the rest is then the standard look.
 */
export interface Brand {
  version: number | null;
  name: string;
  colors: { brand: string; accent: string; text: string };
  chart: string[];
  headingFont: string;
  textFont: string;
  textSize: number;
  logoFileId: string | null;
  /** The logo drawn on the brand colour. */
  logoOnBrandFileId: string | null;
  header: Zone | null;
  footer: Zone | null;
  savedBy?: string;
  savedAt?: string;
  can: { edit: boolean };
}
/** `PUT` of the same route: the whole brand, over the version the person last saw. */
export type BrandSave = Omit<Brand, 'version' | 'can' | 'savedBy' | 'savedAt'> & { baseVersion: number | null };

/** What an open document is filled from. `restoreDays` is how long one that is deleted can be brought back. */
export type WrittenItem = { restoreDays?: WrittenRecord['restoreDays'] } &Pick<WrittenRecord, 'id' | 'kind' | 'title' | 'revision' | 'mayEdit' | 'pieces'> & { updatedAt?: WrittenRecord['updatedAt']; version?: number;can?: WrittenRecord['can']; page?: WrittenRecord['page']; fields?: WrittenRecord['fields']; fieldInfo?: WrittenRecord['fieldInfo']; theme?: WrittenRecord['theme']; toFill?: WrittenRecord['toFill'] };

/* A team's templates (files-service, `/v1/files/written/templates`). */
export type TemplatePage = Omit<Answer<'files_list_templates'>, 'data'> & { data: TemplateRow[] };
export type TemplateRow = Omit<Answer<'files_list_templates'>['data'][number], 'preview'> & {
  /** The top of page one, as the Library's cards draw it. */
  preview: Piece[] | null;
};
/** One template with its pages, whose parts the SDK leaves untyped. A part that may be left out names its option. */
export type Template = Omit<Answer<'files_get_template'>, 'pieces' | 'page'> & { page?: PageSettings | null; pieces: (StoredPiece & { option?: string })[] };
/** The body that makes a document from a template, sent to the create route unchanged. */
export type ComposedDocument = Answer<'files_compose_template'>;
export type SaveAsRequest = NonNullable<NonNullable<Parameters<Files['files_save_as_template']>[0]>['body']>;
export type SavedTemplate = Pick<Answer<'files_save_as_template'>, 'id' | 'name' | 'version'>;
export type TemplateChange = NonNullable<NonNullable<Parameters<Files['files_change_template']>[0]>['body']>;
/** The template a refusal is about, its `details`: the one that has the name, or that someone else changed. */
export type TemplateNow = Pick<TemplateRow, 'id' | 'version' | 'kind' | 'name'>;
/** Where a fact's value is still typed as plain words: a refusal's `details.places`. */
export interface TypedPlace {
  name: string;
  label: string;
  words: string;
  /** The part; `page` for a header or footer, null for a fact's own label or hint. */
  pieceId: string | null;
}
export type ComposeRequest = NonNullable<NonNullable<Parameters<Files['files_compose_template']>[0]>['body']>;

export interface EditRequest {
  baseRevision: number;
  ops: EditOp[];
  sittingId: string;
}
export type DeckRequest = Omit<EditRequest, 'ops'> & { ops: DeckOp[] };

/** What a save answers, as far as the open page reads it. `changed` is in the order of the operations. */
export type EditReply = Pick<Answer<'files_edit_written'>, 'revision' | 'changed' | 'others'> & { toFill?: WrittenRecord['toFill']; version?: number; updatedAt?: string; /** Every part's id, in order. */ ids?: string[]; pieces: StoredPiece[] };

/** What moved since a revision. With `changed` false nothing else is filled in. */
export type WrittenChanges = Omit<Answer<'files_get_written_changes'>, 'page'> & { page?: PageSettings | null };

export type WrittenRow = Omit<Answer<'files_list_written'>['data'][number], 'preview'> & {
  /** The top of the first page, cut short by the service. Null when none was kept. */
  preview: Piece[] | null;
};
export type WrittenPage = Omit<Answer<'files_list_written'>, 'data'> & { data: WrittenRow[] };

export type TurnChanges = Answer<'files_get_turn_changes'>;
export type PartChange = TurnChanges['changes'][number];
export type TurnUndone = Pick<Answer<'files_undo_written_turn'>, 'revision' | 'version'>;

export type VersionPage = Answer<'files_list_written_versions'>;
export type VersionRow = VersionPage['data'][number];
export type Restored = Pick<Answer<'files_restore_written'>, 'revision' | 'version' | 'previousVersion'>;
export type Deleted = Answer<'files_delete_written'>;
export type Undeleted = Answer<'files_undelete_written'>;

/** What one reply did to one item, with the reply it belongs to. */
export type ReplyChange = Answer<'files_list_written_turns'>['turns'][number]['items'][number] & { turnId: string };
/** One item a reply wrote, as a chat asks about it. */
export interface ReplyWrite {
  turnId: string;
  documentId: string;
}
