/**
 * Document types (documents-service `/v1/document-types`): a team's named set of fields to read from a document,
 * saved as immutable versions, with sample files and the values each should read, and tests that run a version over
 * the samples and score every field. Types come from the generated SDK, so a field renamed in the API fails the typecheck.
 */

import type { OpsAI } from '@chanl-ai/ops-ai';

type Documents = OpsAI['raw']['documents'];
type Reply<K extends keyof Documents> = Awaited<ReturnType<Documents[K]>>;
type Body<K extends keyof Documents> = NonNullable<NonNullable<Parameters<Documents[K]>[0]>['body']>;

/** One record's values by field key. */
export type ExpectedRecord = Record<string, string | number | null>;
type Cell = string | number | null;

export type DocumentFieldType = 'text' | 'number' | 'money' | 'rate' | 'date' | 'boolean' | 'enum' | 'group' | 'list';

/** documents-service types a version's fields as free-form objects; this is the shape the console reads and writes in them. */
export interface DocumentField {
  /** Lowercase letters, digits and underscores. */
  key: string;
  label?: string;
  type: DocumentFieldType;
  required?: boolean;
  description?: string;
  /** The allowed values of an `enum` field. */
  options?: string[];
  /** Confidence between 0 and 1 under which this field goes to review. */
  reviewBelow?: number;
  alwaysReview?: boolean;
  /** A review shows it first and requires it checked. */
  keyField?: boolean;
  /** The fields inside a `group`, or the columns of a `list`. */
  fields?: DocumentField[];
}

export type DocumentTypeVersion = Omit<Reply<'document_types_get_version'>, 'fields'> & { fields: DocumentField[] };
export type DocumentTypeSample = Omit<Reply<'document_types_add_sample'>, 'expected'> & {
  /** One record for a single-record type, a list of records when the type reads several. */
  expected: ExpectedRecord | ExpectedRecord[];
};
export type DocumentType = Omit<Reply<'document_types_get'>, 'versions' | 'samples'> & {
  /** Newest first. */
  versions: DocumentTypeVersion[];
  samples: DocumentTypeSample[];
};
export type DocumentTypeList = Reply<'document_types_list'>;
export type DocumentTypeSummary = DocumentTypeList['data'][number];

// The schema lists `many`, `dateOrder` and `pageImages` as required in a request although documents-service defaults them.
type VersionBody = Body<'document_types_add_version'>;
export type DocumentTypeVersionInput = Omit<VersionBody, 'fields' | 'many' | 'dateOrder'> &
  Partial<Pick<VersionBody, 'many' | 'dateOrder'>> & { fields: DocumentField[] };
export type DocumentTypeInput = DocumentTypeVersionInput & Pick<Body<'document_types_create'>, 'id' | 'name' | 'description' | 'sampleFileId'>;
export type DocumentTypeSampleInput = { fileId: string; expected: ExpectedRecord | ExpectedRecord[] };

/** What a version sends the model for a document, with a marker where the document goes. */
export type DocumentTypePrompt = Reply<'document_types_get_prompt'>;
/** The estimate a page at each reading level, and the level the team reads at when nothing names one. */
export type ReadingCost = Reply<'documents_reading_cost'>;
export type ReadingTier = ReadingCost['teamDefault'];

/** Files read with a version before it is saved, each value beside the one the file holds. */
export type DocumentTypeTry = Reply<'document_types_get_try'>;
export type TriedFile = DocumentTypeTry['files'][number];
export type DocumentTypeTryEstimate = Reply<'document_types_try_estimate'>;
export type DocumentTypeReadFiles = Reply<'document_types_read_files'>;

/** What testing a version spends, before it runs. */
export type DocumentTypeTestEstimate = Reply<'document_types_test_estimate'>;
export interface FieldComparison {
  expected: Cell;
  got: Cell;
  match: boolean;
}
type ServedRun = Reply<'document_types_get_test'>;
export type DocumentTypeTestStatus = ServedRun['status'];
export type DocumentTypeTestFieldScore = NonNullable<ServedRun['result']>['fields'][string];
export type DocumentTypeTestSampleResult = Omit<NonNullable<ServedRun['result']>['samples'][number], 'fields'> & {
  /** Per field, one comparison for each record that names it. */
  fields: Record<string, FieldComparison[]>;
};
export type DocumentTypeTestResult = Omit<NonNullable<ServedRun['result']>, 'samples'> & { samples: DocumentTypeTestSampleResult[] };
export type DocumentTypeTestRun = Omit<ServedRun, 'result'> & { result?: DocumentTypeTestResult | null };
