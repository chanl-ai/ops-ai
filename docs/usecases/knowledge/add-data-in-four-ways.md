# Add data in four ways without leaving the page

Status: draft. Id: `uc-1306`. Service: `kb-service`. Layers: api, ui.

Short title: Add data in four ways without leaving the page

## Story

As a knowledge owner filling a knowledge base, I want one menu with four ways to add data, each a short dialog named
like its menu item, and one message that says what became of what I added, so that I never leave the page to find out
whether a file was read, a page replaced another or a sync began.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | admin | Adds files, a page, an existing source, a website and a push source to the base Fees, and makes a second base |
| Priya | member | Opens the same menu (ui layer, once member wording is built) |

## In this example

The base Fees gets three files, one of them `broken.pdf`, a PDF that asks for a password and cannot be read. The team has
25 small sources, two of them already attached to Fees. No model is called.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The menu offers four ways, and each dialog is titled like its item | ui | 1 | 1 |
| S2 | Files that are added are counted as ready, being read or failed, the failed one by name, and the count equals the Documents tab | api | 2 | 2 |
| S3 | A page without a title is refused, with the error under Title and the text kept | api | 3 | 3 |
| S4 | Closing a dialog asks first only after something was typed | ui | 4 | 4 |
| S5 | A page under a title the base has warns before saving and replaces on request | api | 5 | 5 |
| S6 | Use an existing source marks what the base reads, gives the total and finds a source by search | api | 6 | 6 |
| S7 | An app that is off is turned on and set up in the same dialog, and Pushed by API is offered to anyone who may create a source (the dialog itself at the ui layer, steps 7 and 8) | api | 7, 8 | 8 |
| S12 | A file of each kind the form takes text from (md, txt, csv, html, docx, xlsx, pptx; a PDF in S2) is read and found by search (checks 2d to 2j) | api | 2 | 2 |
| S8 | A website's limits and patterns are changed on its Settings, and a cleared pattern row is not saved (not scripted yet) | ui | 9 | 9 |
| S9 | Files are added on the source page | api | 10 | 10 |
| S10 | A push source shows its id, address and a sample request, waits for items, and the sample request makes one document | api | 11 | 11 |
| S11 | A new base opens when one of its files fails or its files are refused, says so and offers to try a failed file again (steps 12 and 12b; checks 12 and 12c) | api | 12 | 12 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| kb-service, files-service, documents-service | the harness's `kb()` for the api layer; the ui layer starts the console stack and a small site |

Run: `make usecase-test UC=uc-1306 LAYER=api`.

## Steps and expected results

Connect an app is hidden until the knowledge service serves the list of apps its first step shows: one switch in the
console (`CONNECT_APP_SHOWN`, off) decides the menu item, the dialog and the empty tabs' words. Steps 7, 8 and 11 describe
it with the switch on; with it off the menu does not offer it.

| # | Step | Expected |
|---|---|---|
| 1 | Open Add data source | Upload files, Write a page, Website or sitemap and Use an existing source; Connect an app too only while its switch is on (see below); nothing else |
| 2 | Upload `fees.md`, `limits.pdf` and `broken.pdf` | The title is Upload files; the message counts the files that are ready or being read and one failed, by name; the counts equal the Documents tab after it settles. One file of each other kind, added to a second base, is ready and a search for the word only that file holds returns its passage |
| 3 | Write a page, press Add page without a title | The error is under Title; the text is kept; nothing is saved |
| 4 | Type text, close | Asked to discard; with no text, it closes without asking |
| 5 | Write a page under the title of a page the base has | Warned before anything is saved; Replace says "replaced", and the base has one document of that title |
| 6 | Use an existing source | The 25 sources the service lists, the two the base reads marked Attached and not to be picked, the total, and search finds the 25th |
| 7 | Connect an app | Two steps; the apps that offer knowledge, each with its state and one next step, Pushed by API last, no files or typed text; a word no app has says so and Clear search brings the list back; a builder is not offered Turn on; an admin turns an app on and its next step shows in the same dialog |
| 8 | Choose Website | Website is the first row; Set it up opens with Create and sync; closing with nothing entered does not ask. Adding the small site's start address and reading the message is not scripted yet |
| 9 | Open that source, Settings, change the page limit, save, reload | The new limit; a cleared pattern row is gone |
| 10 | On the files source, Add files | The file is in the base |
| 11 | Pushed by API: name it, Create source, open the source | A name only and one line that says what is made; then "ready to receive items"; the source's page has its id, address and a sample request, and the sample request makes one document |
| 12 | New base with `broken.pdf` and `fees.md` | The base opens with one document, names the other, and offers Try again for that file |
| 12b | New base with 51 files, one more than one request adds | The base is made and opens on Documents; the message says its files were not added, with the reason |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1306-api.py` | written; see the run below |
| ui | `kb-service/scripts/test-uc-1306-ui.mjs` | written, not run: steps 1 to 8, 11, 12 and 12b. Step 9 has no script at either layer; step 10 is proved at the api layer only |

## Non-vacuous check

API steps 2d to 2j fail, each with no passage, when the search asks for another word. API step 5b fails with two documents of the title when the second page is saved under another name; step 6a fails when
no source is attached at creation. The words of each message are held by the console's `sync-toast.test.ts`.
