/**
 * Every call the console makes about written items, and which of them a service answers today. A call marked
 * MOCKED_ROUTE is answered only on a console with no real service (lib/api/mock/written); beside real services it is
 * left out, so the screen reads as it did. `pnpm check:release` refuses a release while one is left.
 */
import type { ListParams } from '@/lib/types/query';
import type { Brand, BrandSave, ComposedDocument, ComposeRequest, DeckRequest, Deleted, EditReply, EditRequest, ExportChoices, ExportFormat, ExportJob, Layout, ReplyChange,ReplyWrite, Restored, SaveAsRequest, SavedTemplate, Template, TemplateChange, TemplatePage, TurnChanges, TurnUndone, Undeleted, VersionPage, WrittenChanges, WrittenKind, WrittenPage, WrittenRecord } from '@/lib/types/written';

export interface WrittenApi {
  list(kind: WrittenKind, params: ListParams): Promise<WrittenPage>;
  get(id: string): Promise<WrittenRecord>;
  /** Only what moved since revision `since`. */
  changes(id: string, since: number): Promise<WrittenChanges>;
  /**
   * The same key again gives the item the first call made. A deck with `fieldsFrom` and no parts gets its slides from
   * that document, with its values and look.
   */
  create(input: { kind: WrittenKind; title: string; fieldsFrom?: string } | ComposedDocument, key: string): Promise<WrittenRecord>;
  /** The team's templates by name. */
  listTemplates(params: ListParams): Promise<TemplatePage>;
  /** One template with its pages; refused `template_changed` when `version` is not the one offered. */
  template(id: string, version: number): Promise<Template>;
  /** The body for `create`, with only the passages kept. Saves nothing. */
  composeTemplate(id: string, request: ComposeRequest): Promise<ComposedDocument>;
  /**
   * A template made from the document, which stays as it is. Refused `literal_values` with the places where a
   * fact's value is still typed until `confirm`, and `name_taken`, naming the team's template of that name, which
   * `replaces` then writes over.
   */
  saveAsTemplate(id: string, request: SaveAsRequest): Promise<SavedTemplate>;
  /** A new name or description, over the version last read: `template_changed` when it moved on. */
  changeTemplate(id: string, request: TemplateChange): Promise<SavedTemplate>;
  /** For good. Documents made from it stay. */
  deleteTemplate(id: string, version: number): Promise<unknown>;
  edit(id: string, request: EditRequest | DeckRequest): Promise<EditReply>;
  /** What each reply changed. The route takes the replies' ids; the documents are named for the mock. */
  replyChanges(writes: ReplyWrite[]): Promise<ReplyChange[]>;
  /** The old and new words of what one reply wrote in one item. */
  turnChanges(id: string, turnId: string): Promise<TurnChanges>;
  /** Puts back what one reply wrote, as a new version. */
  undo(id: string, turnId: string, baseRevision: number): Promise<TurnUndone>;
  /** Puts back what an Undo took out. */
  redo(id: string, turnId: string, baseRevision: number): Promise<TurnUndone>;
  /** Newest first. */
  versions(id: string, params: ListParams): Promise<VersionPage>;
  /** The item as it was at one version. */
  version(id: string, version: number): Promise<WrittenRecord>;
  /** A new version equal to an earlier one; refused when `baseRevision` is not the newest. */
  restore(id: string, input: { version: number; baseRevision: number }): Promise<Restored>;
  remove(id: string): Promise<Deleted>;
  undelete(id: string): Promise<Undeleted>;
  /** The deleted items that can still be brought back. */
  listDeleted(kind: WrittenKind, params: ListParams): Promise<WrittenPage>;
  /** Which formats can be made, and the files already made or being made. */
  listExports(id: string): Promise<ExportChoices>;
  /** Makes a file of the newest version. The same key again gives the same job. */
  startExport(id: string, format: ExportFormat, key: string): Promise<ExportJob>;
  getExport(id: string, exportId: string): Promise<ExportJob>;
  cancelExport(id: string, exportId: string): Promise<ExportJob>;
  /** A link to a made file's bytes. */
  /** `name` is what the service calls the file; absent where it says nothing. */
  exportFile(id: string, exportId: string): Promise<{ url: string; name?: string }>;
  /** The layouts a slide may have. */
  layouts(): Promise<Layout[]>;
  /** The team's brand; the standard look with `version: null` where the team has none. */
  brand(): Promise<Brand>;
  /** Stores the next version; refused `stale_revision` when `baseVersion` is not the current one. */
  saveBrand(input: BrandSave): Promise<Brand>;
}

export const MOCKED_ROUTE = 'MOCKED_ROUTE';

/**
 * A call of this API; or `answer`, which goes with a chat send; or `setZones`, typing the header and footer, which `edit`
 * saves as a `setPage` operation.
 */
export type WrittenCall = keyof WrittenApi | 'answer' | 'setZones';

export const WRITTEN_CALLS: Record<WrittenCall, 'real' | typeof MOCKED_ROUTE> = {
  list: 'real',
  get: 'real',
  // An open document asks only for what changed since its own revision (hooks/written-queries.ts, useWrittenItem).
  changes: 'real',
  create: 'real',
  listTemplates: 'real',
  template: 'real',
  composeTemplate: 'real',
  saveAsTemplate: 'real',
  changeTemplate: 'real',
  deleteTemplate: 'real',
  edit: 'real',
  setZones: 'real',
  replyChanges: 'real',
  turnChanges: 'real',
  undo: 'real',
  redo: 'real',
  // A chat send that answers a "which one?" question.
  answer: 'real',
  versions: 'real',
  version: 'real',
  restore: 'real',
  remove: 'real',
  undelete: 'real',
  listDeleted: 'real',
  brand: MOCKED_ROUTE,
  saveBrand: MOCKED_ROUTE,
  listExports: 'real',
  startExport: 'real',
  getExport: 'real',
  cancelExport: 'real',
  exportFile: 'real',
  layouts: 'real',
};
