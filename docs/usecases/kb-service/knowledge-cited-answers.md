# A banker asks an agent and gets an answer cited by page and section from uploaded PDFs

Status: passing. Id: `uc-080`. Service: `kb-service`. Layers: api.

The card's tasks name uc-074 for this layer; uc-074 was already the console's chat-thread use case, so this one takes
the next free id.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| kb-service on its own migration chain, uploads in a temporary folder | started by the script (`kb(files_dir)`) |
| agents-service on the scripted model, searching that kb-service | started by the script (`agents(kb_url=...)`) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a knowledge base with no owner | 400 `collection_without_owner` |
| 2 | Create it with an owner, a file source attached to it, upload two text PDFs, a blank scanned page, a password-locked PDF and a PDF that opens without a password but restricts printing, sync | the two text PDFs and the restricted one indexed with their page counts; the blank scan is read in the background (the sync returns with it `reading`), then, where the server reads scans, is indexed with a plain warning that no text was found in its picture (a drawing is not a failure), and where it cannot read scans fails with plain words that say no text could be read and what to upload instead, with no internal code; the locked PDF fails saying it is locked with a password and asking for a copy without one |
| 3 | Ask the knowledge base how many payments a borrower who lost their job may defer (the policy PDF's metadata title is "(anonymous)") | first citation: hardship.pdf, its file name, page 1, section Eligibility |
| 4 | Ask about the weather in Lisbon | no citation, `noAnswer` |
| 5 | Upload a new rate sheet under the same name, sync, ask for the fixed rate | every citation is v2; the old rate (4.89) is gone |
| 6 | Read the Changes feed for the knowledge base | one row, v1 to v2 |
| 7 | An agent granted the knowledge base answers the step 3 question in chat | the reply cites page 1, section Eligibility; the thread names the knowledge base |
| 8 | An agent not granted it opens a thread on it | refused (422, "cannot search") |

The scripted model cites `[1]` on any turn that carries passages and has no other script (`tests/conftest.py`), so
step 7 checks that kb-service's passage reaches the reply with its page and section, not a model's wording.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-080-api.py` | passing |

In the console: uc-075's ui script turns a department's PDFs into an answer cited by page and section.

## Non-vacuous check

Step 7 was seen failing (no citations) while the scripted model cited only questions about wire limits, although
kb-service answered the search; it passes once the passage reaches the reply. Steps 3 to 6 cannot pass without
kb-service: agents-service's fixture store holds none of these documents.
