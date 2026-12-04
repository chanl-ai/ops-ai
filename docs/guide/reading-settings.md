# Reading settings for documents

Status: current. How documents-service reads a file before it extracts fields: the reading tier, the page images
permission, OCR, the page limits, what a page costs and why a read can end up on a different tier than it asked for.

## The two tiers

| Tier | How the pages are read | Who reads the fields |
|---|---|---|
| Fast | The file's text layer, and OCR (Tesseract) on pages that have none | Reader 1 reads the page Markdown; the second reader and the judge get the same text |
| Accurate | A vision model transcribes each page image into Markdown, up to 50 pages; later pages are read like Fast | Reader 1 reads that Markdown; the second reader and the judge also see the page images, turned upright |

Each read records the tier it used in `readingTier`: `asked`, `used`, a `reason` when the two differ, and `pages`,
one row per page naming its reader (`model`, `ocr` or `text`). A page the vision model was asked for and did not
transcribe also has `missed`, how the model ended (for example `reply_cut_off`); it was read from its text layer or
OCR instead. `GET /v1/documents/readings/{fileId}` returns the
kept Markdown per page and the tier it was read with, without calling a model.

## Which tier a read uses

The first of these that names a tier decides:

| Order | Source | Set by |
|---|---|---|
| 1 | The call: `readingTier` (`fast` or `accurate`); the older `pageImages: true` means accurate | The caller |
| 2 | The document type version's tier | A builder, on the type |
| 3 | The team's `readingTier` policy | A person with `documents.manage` in the team |
| 4 | Accurate where the team's `pageImages` policy allows it | |
| 5 | Fast | |

A read with fields of its own and no document type follows the same order, so in a team where page images are on it
reads Accurate. Name `readingTier: "fast"` on the call to keep such a read on the text layer.

## The page images permission

Accurate sends page images to the model provider, so it needs the team's `pageImages` policy, which is off until the
team turns it on. The older `pageImages: true` on a call with no document type also needs `documents.manage`, as
turning page images on for a document type does; `readingTier: "accurate"` is bound by the team's policy alone.

| Situation | What happens |
|---|---|
| The call names `readingTier: "accurate"` and page images are off | The call is refused with 400 `validation_failed` before any model call: a team setting, not a role, stops it |
| The type or the team names Accurate and page images are off | The read runs Fast, and `readingTier.reason` says: "Page images are not allowed in this team, so the pages were read from their text layer and OCR." |
| The team's reading tier cannot be read (platform-service is out of reach) | The read runs Fast, as if the team had chosen it |
| The vision model does not transcribe a page (its reply is cut off, declined or empty) | The page is read from its text layer or OCR, and its `readingTier.pages` row has `missed` with the model's ending code |
| The vision model does not transcribe a page and the page has no text layer or OCR text | The read fails with that ending's code (for example `reply_cut_off`), and the message names the page: "Page 2 was not read. ..." |
| An Accurate read of a picture-only file longer than 50 pages, with OCR off | The read fails with `page_limit`: the vision model reads the first 50 pages, and OCR reads the rest |
| A document type saved with more than 150 fields before the cap | It still reads; only saving a new version applies the cap |
| Page images are on but the model alias is not cleared for images | The read goes on with text alone, and `imageRefused` says: "The model alias `<alias>` is not cleared for page images." |

## OCR

An extraction reads with OCR set to auto by default: OCR runs only on pages that have no text layer. `ocr: false`
reads text layers only, so a scan has no words, and its fields are located on the page rather than boxed.

## Page limits

| Limit | Value |
|---|---|
| Pages read from one file | at most 2,000 |
| Pages a call reads | `maxPages` reads only the first pages; `maxTokens` stops at a ceiling on the text sent, and the answer says `partial` |
| Whole page images sent with one call | at most 4 |

## Cost per page

`GET /v1/documents/reading-cost` returns a per-page figure for each tier, labelled Estimate. The console does not
show it yet.

| Tier | Estimate per page |
|---|---|
| Fast | $0.0120, an upper bound: it was measured with page images, which Fast never sends |
| Accurate | $0.0128 |

## Checks that reject a document

A document type's check with `onFail: reject` ends the read as failed when the check fails, with the error code
`check_rejected` and the check's id in the error's details. Neither the judge nor review runs for that document. In a workflow, the Extract step takes its error port with that code.
`onFail: judge` sends what the check names to the judge, and `onFail: review` sends it to a person.

## Correcting a read

People correct a read one field, cell or row at a time, and each change names the extraction's `revision`. A stale
revision answers 409 and writes nothing. Setting one field (`PATCH .../fields/{key}`) takes `revision` as optional, because callers written before rows and confirms existed send none: such a change is not checked, and the last writer wins. Adding or removing a row and confirming require it. The SDK pages show the calls: [Python](../sdk/python.md#correct-a-document-read)
and [TypeScript](../sdk/typescript.md#correct-a-document-read).
