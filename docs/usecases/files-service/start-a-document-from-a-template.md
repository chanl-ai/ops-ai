# Start a document from a template

Status: current. Id: `uc-1342`. Service: `files-service`. Layers: api, sdk, cli, ui.

Short title: Start a document from a template

## Story

As a loan officer, I want to start a proposal from my team's template so that I get a finished document of several
pages in which everything I still have to fill in is marked and counted.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin of `team_ops` | Gives the team the two starter templates |
| Ravi Menon | viewer in `team_ops` | Makes a loan proposal from the template, fills it in and downloads it |
| James Richardson | builder in `team_ops` | A colleague; does not find Ravi's document |
| Sam Adeyemi | admin of `team_security` | His team was never seeded and has no templates |

## In this example

In this example we will load a team's templates, make a loan proposal for Alder Street Bakery LLC from one without the
passage on payments, fill in two facts, write over a place, add the bank's logo, and download the Word file
with the note on page one and without it. It assumes the seeded Harbor & Pine people, and for the page count docker
with the converter image (`make converter-up` builds it).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | An admin loads the two templates into the team, and doing it again changes nothing | api | 1 | 1 |
| S2 | A viewer picks the loan proposal without "Payments and fee" and gets one document, however often the press is sent | api | 2-3 | 3 |
| S3 | One number says what is left to fill in, wherever it is read, and it follows every save and Undo | api | 4-6 | 4 |
| S4 | The Word file holds the logos, and has six pages with the note on page one and after the note is deleted | api | 7-8 | 8 |
| S5 | The document is its maker's alone, and a team that loaded none has no templates | api | 9-10 | 10 |
| S6 | A person presses New, finds the loan proposal chosen with its pages beside the list, and lands in the document | ui | 11-13 | 12 |
| S7 | "20 left" walks every open thing in turn, and the note is deleted with its own button | ui | 14-18 | 14 |
| S8 | An admin saves an own filled-in proposal as a template, and none of its facts goes along | api | 19-20 | 20 |
| S9 | A builder saves the open document as a template from its menu and starts from it | ui | 21-22 | 22 |
| S10 | A builder saves over a template, renames it and deletes it from the list in New | ui | 23-25 | 24 |
| S11 | A builder downloads the document for Word and for PowerPoint | ui | 26 | 26 |
| S12 | A person deletes a document by script and brings it back | sdk | 27 | 27 |
| S13 | A person deletes a document from the command line and brings it back | cli | 27 | 27 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The converter image, to count the Word file's pages | `make converter-up` |

## Steps and expected results

Each step is something a person does through the public SDK, the CLI or the console. A step the product cannot do yet
stays in the table as **Open**, and a card is filed for it; the script never reaches around the product with a helper.

| # | Step | Expected |
|---|---|---|
| 1 | Priya loads the team's templates, twice. Ravi tries too | The first run adds the loan proposal and the monthly report; the second keeps both and adds or updates none. Ravi is refused (403) |
| 2 | Ravi lists the templates, reads the loan proposal and composes it with every passage but "Payments and fee" | The loan proposal is in the list, beside any the team made itself. Composing answers the body of a new document and saves nothing |
| 3 | Ravi makes the document from that body, and the same request is sent a second time | One document. The second answer names the same document, and Ravi's list holds it once |
| 4 | Ravi reads the document and opens the list before a download | 17 things are left to fill in, the note among them, in the answer of the create, in the read and in the download list, which no longer has `missing` |
| 5 | Ravi fills in the borrower and the lender | 15 left, in the save's answer and in the read |
| 6 | A reply writes over the place that says what secures the loan, and Ravi undoes it | 14 left after the reply; 15 after Undo, and the place is marked again |
| 7 | Ravi adds the bank's logo to the cover and to the header, and downloads the Word file | The file holds a picture on the cover and in the header, and the header no longer says the lender's name |
| 8 | Ravi deletes the note and downloads again | In the first file the note stands before the first page break. Both files have six pages. 14 left |
| 9 | James and Priya open Ravi's document | Not found (404) for both |
| 10 | Sam lists his team's templates and asks for this team's loan proposal | An empty list, and not found (404) for the template and for composing it |
| 11 | Ravi presses New in Library, Documents | The dialog opens with "Loan proposal" chosen and its real pages drawn small beside the list |
| 12 | He unticks "Your business today", sees that page go, ticks it again, unticks "Security" and presses Use template | He lands in the document. The answer to the press is dropped once and the press repeated: no second compose, and one document |
| 13 | He opens New again while the templates cannot be loaded, and in a team without templates | Blank works as today in both |
| 14 | In a new loan proposal with the passages as they come, he reads the bar and presses it again and again | "20 left" (19 without "Security"). It opens the first open thing, then the next, in the service's order; in a table it goes to the next open cell before it leaves the table; on an empty chart it opens the chart's data; after the last it starts again at the top |
| 15 | He fills in a fact, and a second tab writes over a place | The number moves when the save is answered, and within 15 seconds for the other tab's change |
| 16 | He changes one word inside a place, as a spelling suggestion does, and joins a marked paragraph with the one above | The place is taken whole or stays whole, and the mark is not lost |
| 17 | He offers a file that is no picture as a logo | It is refused with a message, and the document is unchanged |
| 18 | "Next" reaches the note on page one; he presses "Delete note" | The note stands under the cover on page one. Deleting it takes its box as well, the number goes down by one and the cover is drawn as before |
| 19 | Priya makes a proposal for Oak Clinic, types the client's name once more in the text and saves the document as a template | Refused (422 `literal_values`) with the sentence that holds the name; nothing is saved |
| 20 | She takes the sentence out and saves again; Ravi looks at the templates and composes it | The template is in Ravi's list. It asks for the client with no value, and the clinic's name is nowhere in it |
| 21 | Beside the chat James types the loan amount once more in the text, chooses More, Save template, and gives a name | The dialog lists what becomes empty. Saving names the place where the amount is still typed, and Show selects it there |
| 22 | He saves it anyway and presses "See it" | New opens with the template chosen and its pages drawn. A name the team has offers to replace that template, and says when its choice of sections would go |
| 23 | He saves the document again under the name he gave it and presses Replace | The team has one template of that name, the newer one |
| 24 | In New he opens the menu of its row and renames it, first to a name the team has | The taken name is refused at the field. The new name shows in the list and as the title, and no document is made |
| 25 | He deletes it from the same menu | It is asked first and says it is for good. It leaves the list and the first template is chosen |
| 26 | James presses Download on the document and picks Word, then PowerPoint | Each file arrives under the document's name. The PowerPoint file holds the document as slides |
| 27 | Ravi deletes his document from a script, looks in Deleted and brings it back | It is listed in Deleted, and after that in his documents again |

## Gaps

| Layer | Gap | Card |
|---|---|---|
| ui | Steps 14 to 17 have no script yet | card: documents |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `files-service/scripts/test-uc-1342-api.py` | red at steps 4 and 8 |
| sdk | `files-service/scripts/test-uc-1342-sdk.py`, on a running stack | written, not yet run |
| cli | `files-service/scripts/test-uc-1342-cli.py`, on a running stack | written, not yet run |
| ui | `files-service/scripts/test-uc-1342-ui.mjs` | steps 11 to 13, 18 to 26; 14 to 17 not written |

## Non-vacuous check

Step 8, "the note stands on page one under the cover, and the Word file has six pages with it and without it": the
pages are counted in the PDF a reader's layout gives, so a note that pushes the first page over, or a cover that no
longer gives up its height, makes seven. Step 4 fails when any answer counts differently from another. Seen failing
on 2026-12-28: at step 8 the Word file with the note had seven pages and the one without it six, and at step 4 the
download list still answered `missing` and no `toFill`.
