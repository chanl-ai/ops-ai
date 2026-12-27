# Knowledge, source and file pages follow what the caller may do with each record

Status: current. Id: `uc-138`. Service: `console`, `kb-service` and `files-service`. Layers: ui.

The knowledge base page worked out from the team role whether to show its edit controls, the source page showed Delete
and its settings to everyone, and the file sheet offered Delete to a chat-only member. Each detail now carries canEdit
and canDelete from the write routes' own check, and the pages follow them.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and OPA :8181 | `make db-up` |
| Free use-case ports | agents, kb, files, platform-service and console |

Priya is Operations' admin and Ravi its viewer. The script uses Operations' first seeded knowledge base and source, and
uploads three files as Priya. The second is one a scanner found clean and the third one it found infected; where files
are not scanned the script records those two verdicts. It reads from files-service whether files are scanned and expects
the words that belong to that; `OPS_USECASE_FILES_SCANNING=eicar` runs it on a stack that scans.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya and then Ravi open the base, the source's settings and the file | Each page is read-only exactly when the record's canEdit is false, and the file's Delete is off exactly when canDelete is false |
| 2 | Compare the two | Priya may change the base and Ravi may not |
| 3 | Each opens the file's sheet, then finds the file in the Files list | Where files are not scanned, the sheet's header and the file's row both say "Not scanned", and neither says "Clean"; where they are, both say "Clean" |
| 4 | Priya opens the sheet of a file a scanner read and found clean, then finds it in the Files list | The sheet's header and the file's row say "Clean", the details' Scan row names the scanner, and "Not scanned" appears in none of them |
| 5 | Priya opens the Scan filter on the Files page | It offers "Clean or not scanned" where files are not scanned and "Clean" where they are |
| 6 | Priya presses Upload on the Files page and chooses a new text file | Where files are not scanned, the dialog says "Uploaded · not scanned", not "scan clean" or that files are scanned before anyone can open them; where they are, it says "Uploaded · scan clean" |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-138-ui.mjs` | passing |
