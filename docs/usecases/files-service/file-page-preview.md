# A file's page shows its preview or says why not

Status: current on main. Id: `uc-629`. Service: `files-service` with documents-service. Layers: ui.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | An admin or a viewer opens a PDF or an image and sees its pages, a text file as text, a markdown file drawn (its image and script left out), a CSV as a table with its row count, and a Word file with the reason and the download, with no outage banner | ui | 1, 2, 3, 5, 6, 7 | 1 |
| S2 | A file whose stored bytes are gone says so in its preview, and the page around it still works with no outage banner | ui | 4 | 4 |
| S3 | A file not yet read for text is a normal state: no request answers 404 and none is cut short | ui | 1, 2, 3, 4 | 4 |
| S4 | A citation opens a file at its page: page 4 of a four-page PDF is inside the viewer's frame | ui | 8 | 8 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| platform-service, files-service and documents-service | started by the runner's UI stack (`withUiStack`, platform sign-in) |
| People | Priya Shah (admin of `team_ops`) and Ravi Menon (viewer); password `northfield-demo` |
| Files | Uploaded by the script: a PDF, a PNG, a text file, a markdown file, a CSV, a Word file, a four-page PDF and a PDF whose stored object the script removes |

## Steps and expected results

Each step runs as Priya and as Ravi, at 1280 and 390 wide.

| # | Step | Expected |
|---|---|---|
| 1 | Open the PDF's page | Its pages show |
| 2 | Open the image's page | It shows as a page |
| 3 | Open the text file's page | Its text shows in a block |
| 4 | Open the PDF whose bytes are gone | The preview says the file's content is missing from storage; the name, tabs and fields still show |
| 5 | Open the markdown file's page | The heading, list and table are drawn; the image is replaced by "[Image blocked: tracker]"; no request to the image's address; the page title is unchanged |
| 6 | Open the CSV's page | A table with the header and its rows, the quoted comma kept in one cell, and the row count |
| 7 | Open the Word file's page | "No preview for .docx files. Download it to open it." with a Download button |
| 8 | Open the four-page PDF at `?page=4` | Page 4 is inside the viewer's frame, not below it |

Every step: no "can't reach its services" banner, no failed request, no 404 from `/v1/documents/layout`, and no sideways scroll.

## What would make a step pass with the code broken

| Step | Guard against a vacuous pass |
|---|---|
| 0 | The script checks it removed exactly one stored object before the walk |
| 1-4 | Failed requests and layout 404s are collected from the browser, not from the page's text |
| 8 | Page 4 is below the frame when the Files route does not pass the page number to the viewer (`files/[id]/page.tsx`) |

## Scripts

| Layer | Script |
|---|---|
| ui | `docs/usecases/files-service/scripts/test-uc-629-ui.mjs` |
