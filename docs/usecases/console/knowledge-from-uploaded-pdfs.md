# A department's PDFs become a cited answer

Status: current. Id: `uc-075`. Service: `console`. Layers: ui.

## Preconditions

| Needs | How |
|---|---|
| kb-service | the ui harness starts it on the run's database |
| platform-service's dev seed | James Richardson; password `northfield-demo` |
| The demo PDFs | `services/kb-service/seed/pdfs/` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James creates a knowledge base | kb-service answers 201; the `owner` sent is his email, filled in by default |
| 2 | Add source > Files: he uploads the branch operations manual, then Create and sync, and opens the source from the toast | the upload goes to files-service (201); the source is created with the file by id (201); the item reads Indexed |
| 3 | He searches the knowledge bases list for it | one row |
| 4 | An agent granted only this base is asked the daily ATM limit; he opens the citation | the popover shows the Branch Operations Manual with page, passage, section and version; Open at passage shows the PDF's passages with the cited one marked and in view |
| 5 | A second version of the file is uploaded under the same name and synced | the Changes page lists it, and the v1 citation then opens the v2 document with no passage marked |
| 6 | A markdown file is pushed into the base and he asks about its fact; he opens the citation | the sheet opens on Passages and asks for no file link; opening Content asks for exactly one and shows the text. He closes the sheet and opens the same citation again, with the file already cached: it opens on Passages and asks for no link |
| 7 | A four-page PDF with a heading only on page 1 is pushed, and he asks about a fact printed on page 3; he opens the citation | the citation names page 3, and the sheet opens on Content with page 3 inside the viewer's frame |
| 8 | In a chat he attaches a text file with Attach files and opens its chip | the file opens in a side sheet, and the message he was typing is still there after it closes |
| 9 | Throughout | no knowledge call answers 404 and no page error |

Step 5 uploads through kb-service directly: the source page has no "add files" control.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-075-ui.mjs` | passing |

## Non-vacuous check

Step 2 fails if the file dialog creates the source with no files: no request reaches the source's files route.

Step 6 fails when the sheet asks for its file link while Passages is showing, including the second open, where the Content tab
used to mount for one render before an effect moved the sheet to Passages. Step 7 fails when a passage is labelled with its
section's first page (p.1) instead of the page its text starts on, and when the sheet does not pass the cited page to the
viewer. Step 8 fails when the chip is not a button that opens the file.
