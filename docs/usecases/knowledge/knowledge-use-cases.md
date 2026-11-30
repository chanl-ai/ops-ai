# Knowledge use cases

Status: current (draft). Every use case about making a knowledge base, filling it, keeping it current, setting who reads
it and citing what it says, with the jobs written so far, where each old id went, and what is left. Knowledge that only
feeds another area's job (an agent's test reply, a chat bubble, a workflow step, a scanned file) belongs to that area's
list and is named in the last table.

One boundary rule sorts every id: a use case is in this area when its subject is the knowledge base itself (its
sources, its documents, its retrieval settings, who may read it, what a search or an answer quotes from it). It is in
another area when knowledge only carries the thing under test. Each job page is written as the workflows area's pages
are: a story, numbered steps in Python, TypeScript and the command line, an `ui.mjs` (and an `api.py` where the SDK has
no call) beside it, and a named step that fails when the job breaks.

## The jobs

Written in batch 1 (job folders):

| Id | Job | What it proves | Layers | Old ids it replaced |
|---|---|---|---|---|
| uc-676 | [Write and push knowledge](write-and-push-knowledge/page.md) | A written page is indexed and found at once, a pushed item sent twice changes nothing, new content under the same name is the next version, a file source refuses a push; the console adds a typed page | api, sdk, cli, ui | the old uc-676 sdk and cli scripts and the kb-service story page |
| uc-096 | [Make, fill, ask and retire a knowledge base](make-fill-ask-and-retire-a-knowledge-base/page.md) | A base is made, a file and a page are added and indexed, a question finds the file's passage, the base is retired; the console also shows a scan that fails with its reason and the retire dialog | sdk, cli, ui | the old uc-096 page and console script |
| uc-080 | [Cite the answer](cite-the-answer/page.md) | An answer names its document, section and version; PDFs are cited by page; a scan with no text fails with its reason; a rewritten policy is quoted at its next version only; the console opens the cited page and Changes shows v1 to v2 | api, sdk, cli, ui | the old uc-080 api script and uc-075's console script |
| uc-129 | [Add files from Files to a knowledge base](add-files-from-files-to-a-knowledge-base/page.md) | A file already in Files and a new upload are added in one call, read and indexed, and kept under a documents source; Files keeps both | sdk, cli, ui | the old uc-129 page and kb-service script |

Not written yet (the next batches, in this order):

| Job | Ids it takes in | State |
|---|---|---|
| Keep a source in sync: a website, SharePoint libraries, Confluence spaces | uc-675 (api, sdk), uc-678 (api, sdk, cli, ui) | pages exist in the old layout (`sharepoint-and-confluence.md`); api scripts are not on `client()` yet (baselined) |
| Set how a base answers: rerank, query rewrite, a long document's pieces | uc-677 (api, sdk, cli, ui), uc-772 (api) | `rerank-and-rewrite.md` exists; uc-772 is `safe` in the api layer already |
| Scope who reads what: knowledge pages follow the caller's cells, usage and refs on one route each | uc-138 (ui), uc-399 (api) | the knowledge half of uc-138; the file sheet's flag belongs to Files and documents |
| Open a source document beside its text | uc-956 (api, cli, ui), uc-957 (api, cli, ui) | pages exist in the old layout only as story pages |

## Open gaps

| Gap | Where it shows | Card |
|---|---|---|
| The TypeScript SDK's `files.upload` keys its retry by the bytes alone, so the same bytes under a new name are refused with 409 on a deployed host | uc-096 step 2 and uc-129 step 1, TypeScript tab, on staging from the second run on; local runs pass | `card: bugs-knowledge` |

## Where the old ids went

Decided 2026-11-30. A deleted id's reason is one of: a job that is gone, or one that two use cases prove. Nothing is
deleted in batch 1.

| Old id | Fate |
|---|---|
| uc-676 | job written: [write and push knowledge](write-and-push-knowledge/page.md). `api.py` and `ui.mjs` are the old scripts moved; the old sdk and cli scripts are deleted because the page's tabs run the same calls (add base, add source, push, search) |
| uc-096 | job written: [make, fill, ask and retire a knowledge base](make-fill-ask-and-retire-a-knowledge-base/page.md) |
| uc-129 | job written: [add files from Files to a knowledge base](add-files-from-files-to-a-knowledge-base/page.md) |
| uc-113 | deleted: folded into uc-096 as step 5 (all three tabs) and ui check 7, so two use cases no longer prove the same picker. Its tools-picker half is uc-agents-1. Deleted: `console/scripts/test-uc-113-ui.mjs` and `console/pickers-search-the-server.md` |
| uc-075 | deleted: it is the console layer of uc-080's job, so its script is that job's `ui.mjs` (ids and names changed to uc-080). Deleted: `console/knowledge-from-uploaded-pdfs.md`; the script moved to `cite-the-answer/ui.mjs` |
| uc-080 | job written: [cite the answer](cite-the-answer/page.md). Deleted: `kb-service/scripts/test-uc-080-api.py` (moved and rewritten onto `client()` and `scratch()` as `cite-the-answer/api.py`; its owner, no-answer and second-version checks are page steps 1, 3 and 4; the chat reply's citation is the ui check, because only the ui stack's scripted model cites) and `kb-service/knowledge-cited-answers.md` |
| uc-675, uc-678 | job: keep a source in sync (next batch) |
| uc-677, uc-772 | job: set how a base answers (next batch) |
| uc-138, uc-399 | job: scope who reads what (next batch) |
| uc-752 | job: cite the answer, a later step (mock and real mode); stays in Agents until then |
| uc-956, uc-957 | job: open a source document beside its text (next batch) |

## Ids this lane did not touch

| Ids | Where they belong | Why they stay |
|---|---|---|
| uc-093, uc-094, uc-331, uc-629, uc-243 | Files and documents | They store, hide, read and preview files and manage document types; knowledge only reads them |
| uc-672 | Files and documents | A scan is read once by documents-service; its citation from a base is the cite-the-answer job's step |
| uc-001, uc-074 | Chat | The answer is drawn in a thread |
| uc-133, uc-764 | Agents | An agent's test reply and its page list the knowledge it uses |
| uc-619, uc-140 | Start | A new team's assistant and the demo walk answer from the sample knowledge |
| uc-756 | Workflows | The workflow only carries a knowledge step |
