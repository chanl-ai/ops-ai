# Read documents into fields

Status: current.

If your team receives invoices, statements or forms and needs their values as fields, this page shows how a builder
describes those fields, adds checks that catch a wrong total before anyone relies on it, chooses how carefully the pages
are read, and lets a person correct what the reader got wrong. A table in the document, such as the lines of an invoice
or the rows of a bank statement, is read as a list of rows, and each row is checked and corrected on its own.

## Before you start

| You need | Where to get it |
|---|---|
| Ops AI running and you signed in | [Quickstart](quickstart.md) |
| The permission to manage documents, to make a document type or change the reading tier | A team admin grants it ([Teams and access](teams-and-access.md)) |
| The permission to edit documents, to correct a read | The same admin |
| A file uploaded to Files, and its id | **Data Gateway › Files**, where the file's page shows its id, or the [HTTP API](../reference/http-api.md) |
| Page images switched on for the team, if you want the accurate tier | **Governance › Policies**, the **Page images to the model** setting, which the Security team decides |

In the console, you can see your document types under **Data Gateway › Document types** and the team's reading tier
under **Governance › Policies**. Everything else on this page has no console screen yet. That covers groups, lists and
checks, the tier on a type or on a single read, the cost per page and row corrections, and you use the HTTP API or the
SDKs for all of it. The samples below use the Python SDK. Routes on this page are written `/v1/...` and are served under
`/api/documents` ([HTTP API](../reference/http-api.md) explains the key and the team header).

## Steps

<!-- site: steps -->
1. **Describe the fields.** A field is text, a number, money, a rate, a date, a true-or-false value (`boolean`, read
   from yes, no, true, false or checked) or one of a fixed list of values. A rate is a percentage read as the number
   printed beside the percent sign: "21.4% APR" and "21,4 %" both read as 21.4, and "2.0% per month" as 2.0. A rate is
   never rescaled to a fraction, and a line that names two different rates, such as "2% to 5%", reads as no value.
   Money written short is read in full: "1.2m" and "USD 1.2 million" as 1,200,000, "500k" as 500,000. M is a million,
   never a thousand. Such a short form has at most three digits before its decimal mark. A comma before one or two
   digits is a decimal: "12,50 EUR" is 12.50. A text with any other letter, or one that can be read two ways, gives no
   value, so a person looks: "1.200 €", "3.49 B", "1,500 K" and "1,284.10 DR" are four of them. A correction of a
   money field is an amount by the same rule; anything else is refused. A number field keeps 12 for "12m", since the
   letter may mean months, and sends it to a person to check. Documents read before an update keep their values until
   they are read again. A group holds fields that belong together, such as the billing address. A list holds rows with
   columns, such as the lines of an invoice. Groups and lists nest up to three levels,
   with at most 150 fields and 30 columns. Add a few
   lines of instructions when the document needs a hint, such as which total to read. Every field, group and list
   needs a `key` that you choose, such as `line_items`.

   ```python tab="Python"
   from ops_ai import OpsAI

   ops = OpsAI.from_login()
   docs = ops.raw.documents
   fields = [
       {"key": "invoice", "type": "text", "required": True},
       {"key": "line_items", "type": "list", "label": "Line items", "fields": [
           {"key": "description", "type": "text"},
           {"key": "amount", "type": "money"},
       ]},
       {"key": "total", "type": "money", "required": True},
   ]
   docs.document_types_create({
       "id": "supplier_invoice",
       "name": "Supplier invoice",
       "instructions": "Amounts are in euros. Read the total, not the subtotal.",
       "fields": fields,
   })
   ```

   ```bash tab="HTTP"
   curl -X POST "https://ops.example.com/api/documents/v1/document-types" \
     -H "X-Api-Key: $OPS_API_KEY" -H "X-Team-Id: $OPS_TEAM" -H "Content-Type: application/json" \
     -d '{"id": "supplier_invoice", "name": "Supplier invoice",
          "instructions": "Amounts are in euros. Read the total, not the subtotal.",
          "fields": [
            {"key": "invoice", "type": "text", "required": true},
            {"key": "line_items", "type": "list", "fields": [
              {"key": "description", "type": "text"}, {"key": "amount", "type": "money"}]},
            {"key": "total", "type": "money", "required": true}]}'
   ```

   If your systems already describe the document as a JSON Schema, send it as `fieldsFrom` with a `jsonSchema` key in
   place of `fields`. An object becomes a group, an array of objects becomes a list, and `required`, `title`, `enum`,
   `format: date` and `type: boolean` carry over. A keyword a field cannot hold, such as `oneOf` or `patternProperties`, is refused with
   its place in the schema, and nothing is saved.
2. **Add checks.** A check compares values across the document, for example that the rows add up to the total.
   Send the checks with the type, or save them as a new version of it. Each version is kept as it was saved.

   ```python tab="Python"
   docs.document_types_add_version("supplier_invoice", {
       "fields": fields,
       "checks": [{"id": "lines_add_up", "kind": "rows_sum", "rows": "line_items[*].amount", "equals": "total"}],
   })
   ```

   ```bash tab="HTTP"
   curl -X POST "https://ops.example.com/api/documents/v1/document-types/supplier_invoice/versions" \
     -H "X-Api-Key: $OPS_API_KEY" -H "X-Team-Id: $OPS_TEAM" -H "Content-Type: application/json" \
     -d '{"fields": [{"key": "invoice", "type": "text", "required": true},
            {"key": "line_items", "type": "list", "fields": [
              {"key": "description", "type": "text"}, {"key": "amount", "type": "money"}]},
            {"key": "total", "type": "money", "required": true}],
          "checks": [{"id": "lines_add_up", "kind": "rows_sum", "rows": "line_items[*].amount", "equals": "total"}]}'
   ```
3. **Choose the reading tier.** Fast reads the text already in the file, and uses OCR on pages that are pictures.
   Accurate has a vision model read each page image first. Set it for the team in **Governance › Policies › Reading
   tier**, on the document type's version, or on one read. [Reading tiers](#reading-tiers) says which one wins.
4. **Read a file.** Name the file and the document type. A read returns its own `id` and `revision`, which correction
   needs, each field with the quote and page it came from and a confidence, a list's rows with their cells, the tier it
   used and the checks that failed.

   ```python tab="Python"
   read = docs.documents_extract({"fileId": file_id, "documentTypeId": "supplier_invoice", "readingTier": "fast"})
   print(read["readingTier"]["used"], read["summary"]["checksFailed"])
   ```

   ```bash tab="HTTP"
   curl -X POST "https://ops.example.com/api/documents/v1/documents/extractions" \
     -H "X-Api-Key: $OPS_API_KEY" -H "X-Team-Id: $OPS_TEAM" -H "Content-Type: application/json" \
     -d '{"fileId": "'"$FILE_ID"'", "documentTypeId": "supplier_invoice", "readingTier": "fast"}'
   ```
5. **Correct what is wrong.** A person fixes one cell, adds a row the reader missed, removes a row that is not on the
   document, or confirms leaves that are right. [Correct a read](#correct-a-read) shows the calls.
6. **Use it in a workflow.** An **Extract from file** step reads a file with the same document type. When a check
   that rejects the document fails, the step leaves by its error port with the code `check_rejected` and the check's
   id, so the workflow can send the file to a person or answer the sender.

## Expected result

The read lists every field with its place on the page. A list shows one row per line of the table, and the checks you
added are named in the summary when they fail. The tier the read used is recorded on the read. A field or a check
that needs a person is marked for review, and the person's corrections are kept next to the original value.

## Reading tiers

<!-- site: compare caption="The two reading tiers and what each one sends to the model" -->
- **Fast**: The file's own text, and OCR on pages that have none
  - **Who reads the page**: The text layer, or OCR for a picture page
  - **Page images sent**: Never
  - **Cost per page**: About $0.012, an upper bound
  - **Needs**: Nothing beyond a model alias ([Models](models.md#aliases))
- **Accurate**: A vision model reads each page image into text
  - **Who reads the page**: The vision model, for up to 50 pages; later pages are read like Fast
  - **Page images sent**: Yes, to the model provider, turned upright
  - **Cost per page**: About $0.013
  - **Needs**: Page images switched on for the team, and a model alias cleared for images

A read uses three roles. A first reader fills the fields, a second reader fills them again, and a judge settles the
fields where the two differ. With Fast, all three work from the page text. With Accurate, the first reader works from
the vision model's text, and the second reader and the judge also look at the page images, so they can settle a field
the first reader got wrong.

Every read records the tier it asked for, the tier it used, a reason when Accurate was asked and Fast was used, and for each page which
reader it came from: `model`, `ocr` or `text`. A page the vision model was asked for and did not transcribe has a
`missed` entry saying how the model ended, for example `reply_cut_off`, and was read from its text layer or OCR
instead.

### Which tier a read uses

The first row that names a tier decides.

| Order | Source | Set by |
|---|---|---|
| 1 | The call: `readingTier` set to `fast` or `accurate`. The older `pageImages: true` means accurate | The person or program making the read |
| 2 | The document type version's `readingTier` | A builder, on the type |
| 3 | The team's **Reading tier** policy | A person who manages documents in the team |
| 4 | Accurate, where the team's page images policy allows it | A Security admin, in **Governance › Policies**, with the page images policy |
| 5 | Fast | Nobody: it is the default |

A read with fields of its own and no document type follows the same order. In a team where page images are on, it
reads Accurate unless the call names `"readingTier": "fast"`.

### Reads that change tier

| Situation | What happens |
|---|---|
| The call names Accurate and page images are off for the team | The call is refused with 400 `validation_failed` before any model is called. The team's page images setting blocks the call, whatever your role allows |
| The type or the team names Accurate and page images are off | The read runs Fast, and the read's tier reason says the pages were read from their text layer and OCR |
| The team's tier cannot be fetched | The read runs Fast, as if the team had chosen Fast |
| The call names Accurate and the team's page images setting cannot be fetched | The call is refused with 503 `policy_unread` |
| The vision model does not transcribe a page: its reply is cut off, declined or empty | The page is read from its text layer or OCR and marked `missed` |
| The vision model misses a page that has no text layer or OCR text | The read fails with the model's code, for example `reply_cut_off`, and the message names the page |
| An Accurate read of a picture-only file longer than 50 pages, with OCR off | The read fails with `page_limit` |
| Page images are on and the model alias is not cleared for images | The read goes on with text only for pages that have a text layer or OCR, and says the alias is not cleared for page images. A page with neither fails the read with `model_unavailable` |

### Read the kept Markdown

Each file is read once into Markdown, page by page, and the Markdown is kept with the tier it was read on. A later read
of the same file on the same tier reuses it, so the pages are not transcribed again. `GET /v1/documents/readings/{fileId}`
returns the kept Markdown for each page with its tier, without calling a model. The vision model's pages are kept only
when it transcribed every page it was asked for. Otherwise the file is read again next time.

## Estimate the cost

`GET /v1/documents/reading-cost` returns a per-page figure for each tier, labelled Estimate. The console does not show
it yet.

| Tier | Estimate per page |
|---|---|
| Fast | $0.0120. This is an upper bound, because the figure was measured with page images and Fast never sends them |
| Accurate | $0.0128 |

## Checks

A check refers to values by their path, such as `total` or `bill_to.name`. To refer to one column across every row of a
list, write `line_items[*].amount`. A check runs only when the values it compares are present, with two exceptions.

- A list with no rows adds up to 0, so an empty table fails the total it should match.
- `required_if` fails when the value it expects is missing.

Checks do not run on a document type that reads many records from one file.

| Kind | Fails when |
|---|---|
| `sum` | The `fields` do not add up to `equals`, within `tolerance` (0.01 unless you set it) |
| `before` | An `earlier` date comes after a `later` one. Either side may be a column |
| `rows_sum` | A column of rows does not add up to `equals` |
| `running_balance` | A row's `balance` is not the one before it (`opening` for the first row) plus its `amount` (or `credit` less `debit`), or the last is not `closing` |
| `format` | A value, or any cell of a column, does not match `pattern` |
| `required_if` | `field` is empty while `when` has a value; a true-or-false `when` that reads false has none, and a true-or-false `field` that reads false is filled |
| `ordered` | A column is not in ascending order |

`onFail` says what a failing check does. Put it on the check next to `kind`, as in
`{"id": "lines_add_up", "kind": "rows_sum", "rows": "line_items[*].amount", "equals": "total", "onFail": "reject"}`.

| `onFail` | What happens |
|---|---|
| `judge` | The values the check names go to the judge, with the page images on an Accurate read and the page text alone on a Fast read. The judge's answer replaces them and the checks run again. This is the default for every kind but `sum` and `before`. A check that still fails goes to review |
| `review` | The values the check names are marked for a person. This is the default for `sum` and `before` |
| `reject` | The read ends as failed with the code `check_rejected` and the check's id. Neither the judge nor review runs for that document |

## Correct a read

People correct a read one field, cell or row at a time. Each call sends the read's `revision`, the number left on it by
the last change. If someone else has changed the read since then, the call returns 409 and saves nothing, so sending the
same row twice cannot add it twice. When you set a single field, `revision` is optional, so programs written before
lists existed keep working. That change is not checked against other edits, and the last one saved wins. Adding a row,
removing a row and confirming all require `revision`.

After each correction the checks and the verdict are worked out again, with no model call, and the original value stays
in the read's `corrections`. The [Python](../sdk/python.md#correct-a-document-read) and
[TypeScript](../sdk/typescript.md#correct-a-document-read) pages hold a full sample.

| To | Call |
|---|---|
| Fix one cell or leaf | `PATCH /v1/documents/extractions/{id}/fields/{key}` with the `path` of the cell, the new `value` and the `revision`. `{key}` is the top-level field, for example `line_items`, and `path` is the cell, for example `line_items[0].amount` |
| Add a row the reader missed | `POST /v1/documents/extractions/{id}/rows` with the `list`, the `index` (counted from 0), the `cells` and the `revision` |
| Remove a row that is not on the document | `POST /v1/documents/extractions/{id}/rows/remove` with the `list`, the `index` and the `revision` |
| Mark leaves as checked and right | `POST /v1/documents/extractions/{id}/confirm` with the `paths` and the `revision`. A group's or list's path confirms everything under it |

A call is refused as a bad request if its path points to nothing, names a column the list does not have, or gives a row
number past the end. A read that belongs to another team returns not found. To correct a read, you need permission to
edit documents in that read's team.

## Limits

| Limit | Value |
|---|---|
| Pages read from one file | At most 2,000 |
| Pages in one split | At most 200 ([Split a document packet](use-cases/split-a-document-packet.md)) |
| Pages the vision model reads in one read | The first 50 |
| Fields in a document type | 150, nested up to 3 levels, with at most 30 columns in a list |
| Checks in a version | 20 |
| Instructions | 4,000 characters |
| Page images sent with one call | At most 4 |
| Reading part of a file | `maxPages` reads only the first pages. `maxTokens` stops at a ceiling on the text sent, and the answer says it is partial |

OCR runs by default on a page with no text layer. To read only the text layers, send `"ocr": false`. A scanned page then
has no text, so the model places its fields on the page without drawing boxes around them.

A type with more than 150 fields, saved under an older limit, still works. The limit applies when you save a new version
of it.

## Next

- [Split a document packet](use-cases/split-a-document-packet.md) cuts one file that holds several documents and reads each with its own type.
- [Answer from your documents](use-cases/answer-from-documents.md) puts files into a knowledge base for questions.
- [Workflows](workflows.md) holds the Extract from file step and its error port.
- [Data handling and masking](../security/data-handling-and-masking.md) explains what leaves for a model provider.
