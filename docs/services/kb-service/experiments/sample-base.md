# Sample project base: 48 documents, 40 questions, today's score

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
route), whose answer is written by the answer model from the passages and cites them. The 40 questions are the product
seat's checked set (`questions.json`): 10 each of a single fact, a table or list, a fact from two documents and a
question the base cannot answer.

| Count | Rule |
|---|---|
| First piece right | The first piece returned holds the passage that answers |
| Right document | Every document the answer rests on is cited, at its page when the question names one |
| Written answer | The answer holds the expected words and none of the words that would show another project's fact |
| Correct decline | An unanswerable question that got `noAnswer` and no citations |
| Confident wrong | An unanswerable question that got an answer; it scores minus one, below a decline |

The set runs twice on the same base. Two runs more than 2 points apart are a failed run, reported and not averaged.
A stack whose answer model is scripted, or whose base has no embedder, records no score (exit 2); so does a run on which
the answer step was skipped on any query ("NOT MEASURABLE").

`python experiments/sample_base/proof.py --check [BASE_DIR]` needs no stack. It finds each question's passage in the text
of the document it names, the expected words in that passage and each unanswerable question's `absent` term in no
document of its project, so a wrong expected answer cannot enter the set.

## Today's score

Taken on a stack with `gpt-4.1-mini` answering and `text-embedding-3-small` embedding, develop plus the answer-wait and
citation fixes, `make kb-proof OPS_PORT_OFFSET=11000`, 48 of 48 documents indexed:

| | Run 1 | Run 2 |
|---|---|---|
| Points | 37 | 37 |
| First piece right | 28 of 30 | 28 of 30 |
| Right document cited | 29 of 30 | 29 of 30 |
| Written answer right | 30 of 30 | 30 of 30 |
| Correct declines | 9 of 10 | 9 of 10 |
| Median / slowest seconds | 1.2 / 1.8 | 1.2 / 2.3 |

Before the fixes the answer step was skipped on 13 of 40 queries at the 4 s search wait and returned passage text as the
answer; once it ran, `gpt-4.1-mini` answered through a forced tool call without `[n]` markers, so every correct answer
was withheld as uncited (1 of 30 right).

| Miss | Why |
|---|---|
| q07, q30: first piece wrong | The right piece ranks below another; not yet fixed |
| q10: right document, wrong page | The diagram on page 2 of the review is cited as page 1 |
| q39: answered | The answer takes the claims project's rate for the clinic project |

## Gotchas

| Trigger | What to do |
|---|---|
| `make kb-proof` prints "no score recorded: ... is scripted" | The stack answers on the fake provider; start it with a real `OPENAI_API_KEY` in `.env` and point `openai-local` at it (`make demo-model MODEL=gpt-5-mini`) |
| "no embedding model" | Add an alias of kind `embedding` named as `OPS_EMBEDDING_ALIAS` (text-embedding-3-small) in models-service, then rerun |
| The base's name already exists (409) | The name carries the time to the second; two runs in one second collide |
