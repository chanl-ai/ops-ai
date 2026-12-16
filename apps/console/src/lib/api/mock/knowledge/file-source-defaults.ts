import type { BaseSourceDefaults } from '@/lib/types/knowledge';
import type { IngestPresetId } from '@/lib/types/knowledge-ingest';

// Kept apart from ./ingest, which a test cannot load, so a test can hold these to kb-service's own lists.

/** The steps the mock starts a file source and a new base's source defaults with, as kb-service's FILE_SPLIT. */
export const FILE_SOURCE_STEPS: BaseSourceDefaults['strategies'] = ['structure', 'context_headers', 'table_rows'];

/** The preset id kb-service names those steps. */
export const FILE_SOURCE_PRESET: IngestPresetId = 'documents';
