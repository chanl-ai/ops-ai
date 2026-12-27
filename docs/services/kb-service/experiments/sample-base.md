# Sample project base: 56 documents, 54 questions, today's score

Status: current, 2026-12-05. Scripts in `services/kb-service/experiments/sample_base/`: `make_base.py` (the documents),
`questions.json` (the fixed questions), `proof.py` (the score). Run with `make kb-proof` on a running stack.

## What it is

Four made-up projects in four industries (claims intake in insurance, a meter data platform in utilities, a small
business lending portal in banking, a clinic scheduling service in healthcare), written from one table of facts per
project. Each project has twelve documents in six formats: a Word decision note written with bold lines instead of
heading styles, an architecture review PDF whose second page is a diagram with no text layer, a change log, a team
roster, runbook and onboarding PDF, meeting notes and a risk register (with a table) in Word, release notes and a
glossary in Markdown, a service levels workbook (xlsx) and a kickoff deck (pptx).

## How a question is scored

`make kb-proof` loads the base into a new knowledge base and asks each question on the query route (the Playground's
route), whose answer is written by the answer model from the passages and cites them. The 54 questions are the product
seat's checked set (`questions.json`): 23 single facts, 10 tables or lists, 10 facts from two documents and 11 questions
the base cannot answer.

| Count | Rule |
|---|---|
| First piece right | The first piece returned holds the passage that answers |
| Right document | Every document the answer rests on is cited, at its page when the question names one |
| Written answer | The answer holds the expected words and none of the words that would show another project's fact |
| Correct decline | An unanswerable question that got `noAnswer` and no citations |
| Confident wrong | An unanswerable question that got an answer; it scores minus one, below a decline |
| False decline | An answerable question that names its subject in other words than its document (an extra word, a longer name, an abbreviation, a hyphen, a plural, a typographic mark, an accented name, a gloss) and got a decline; the output line is `false declines N of 8`, and the set has eight such questions (q ids fd1 to fd8, each with a short note in `make_base.py`) that must all be answered |

The set runs twice on the same base, and each run is scored only on the questions both runs measured. A question whose
answer step timed out or found the model unavailable is asked once more; one still unanswered is left out of both runs,
and the output names it (`left out N with no answer after one retry`). Two runs more than 2 points apart on the same
questions are a failed run, reported and not averaged.

| Exit | When |
|---|---|
| 0 | Every check passed, at no more than 5 cents of model spend per document |
| 1 | A swing over 2 points, a missed question in either run, or spend above 5 cents per document |
| 2 | No score: the answer model is scripted, the base has no embedder, the answer step was skipped for a reason a retry cannot change, or more than 3 questions were left out of a run ("NOT MEASURABLE") |
| 3 | Every check passed but no spend was read, because the stack's model call log is internal (staging) |

The run deletes its knowledge base and then the files it uploaded, also when it fails partway; a file the files service
will not delete is printed to remove by hand. Each run uploads under keys of its own, so a later run never gets back a
file an earlier run deleted.

`--env staging` needs `--team` (the team the run acts in) and refuses `--cold`, which empties a local database's cached
rerank scores. On staging the provider connections are read as the admin account, and locally as the security admin;
`--inspect-as` names another account. A staging run counts no model calls and reads no spend, so it ends with exit 3 at
best.

`--compare BEFORE.json AFTER.json` exits 1 when the after run finds fewer table rows. It exits 2, and says why, when the
two runs are not the same kind of run, are the wrong way round, were taken on the same side of the table rows switch,
were indexed with different embedding models, or both found no table row. Two runs with no embedding model still compare
and the output says "keyword search only": that pass does not clear the switch for a stack that has one. `--twins` exits
1 when any of Swiss franc 1 to 4 does not come back as the first passage on a stack that splits tables into rows; on the
before leg, where tables stay one piece, it prints the misses and exits 0, and `--compare` judges the two legs.

`python experiments/sample_base/proof.py --check [BASE_DIR]` needs no stack. It finds each question's passage in the text
of the document it names, the expected words in that passage and each unanswerable question's `absent` term in no
document of its project, so a wrong expected answer cannot enter the set.

## Today's score

Taken on a stack with `gpt-4.1-mini` answering and `text-embedding-3-small` embedding, develop plus this branch's
fixes, reranking on, `make kb-proof OPS_PORT_OFFSET=11000`, 48 of 48 documents indexed, 46 questions (35 the base
answers, 11 it does not):

| | Run 1 | Run 2 |
|---|---|---|
| Points | 44 | 46 |
| First piece right | 31 of 35 | 31 of 35 |
| Right document cited | 35 of 35 | 35 of 35 |
| Written answer right | 35 of 35 | 35 of 35 |
| Correct declines | 10 of 11 | 11 of 11 |
| Median / slowest seconds | 3.8 / 4.7 | 3.8 / 5.3 |

Reranking adds about 2.5 s a question (median 1.2 s without it) and fixed the first piece on q07, q30, q41 and q42.
The answer step was skipped on 0 of 92 queries.

| Miss | Why |
|---|---|
| q10, q18, q20, q30, q43: first piece wrong | The right piece ranks second or third; the document is cited and the answer is right |
| q46 (run 1 only) | The model answers a reminder-text target from the service levels sheet; declines vary between runs |

## Gotchas

| Trigger | What to do |
|---|---|
| `make kb-proof` prints "no score recorded: ... is scripted" | The stack answers on the fake provider; start it with a real `OPENAI_API_KEY` in `.env` and point `openai-local` at it (`make demo-model MODEL=gpt-5-mini`) |
| `make up` on a new database stops with `demo-model: models-service at http://127.0.0.1:<port> has no provider connection openai-local in this account; CREATE=1 makes it` | Run `CREATE=1 make up`, save the key as `openai` (PUT /v1/provider-keys/openai), point `openai-local` at https://api.openai.com/v1 with key `openai`, add an `embedding` alias of kind embedding on text-embedding-3-small; (until the setup card lands) |
| "no embedding model" | Add an alias of kind `embedding` named as `OPS_EMBEDDING_ALIAS` (text-embedding-3-small) in models-service, then rerun |
| The base's name already exists (409) | The name carries the time to the second; two runs in one second collide |
