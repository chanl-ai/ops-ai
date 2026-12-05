# Sample project base: 49 documents, 40 questions, today's score

Status: current, 2026-12-05. Scripts in `services/kb-service/experiments/sample_base/`: `make_base.py` (the documents),
`questions.json` (the fixed questions), `proof.py` (the score). Run with `make kb-proof` on a running stack.

## What it is

Four made-up projects in four industries (claims intake in insurance, a meter data platform in utilities, a small
business lending portal in banking, a clinic scheduling service in healthcare), written from one table of facts per
project. Each project has twelve documents in six formats: a Word decision note written with bold lines instead of
heading styles, an architecture review PDF whose second page is a diagram with no text layer, a change log, a team
roster, runbook and onboarding PDF, meeting notes and a risk register (with a table) in Word, release notes and a
glossary in Markdown, a service levels workbook (xlsx) and a kickoff deck (pptx). The claims project also holds one
picture whose only text is drawn as pixels.

Forty questions: 30 the base answers (who works on what, how the system fits together, why a choice was made, what
changed, a figure in a workbook, a date in a deck, a number in a picture) and 10 it does not (a budget, a sponsor, a
vendor, an interest rate).

## How a question is scored

An agent holding only this base answers each question; the answer is written by the answer model from the passages it
retrieved and cites them (the knowledge base's `query` route returns the top passage as its `answer`, by design: the
console's Playground shows retrieval, and an answer is an agent turn).

| Count | Rule |
|---|---|
| Correct answer | The written answer holds the expected fact (`answer`, or one of `also`) and cites an expected document, at the page the question names when it names one |
| Correct citation | An expected document is cited, whatever the answer says |
| Correct decline | An unanswerable question that got no cited answer |
| Confident wrong | An unanswerable question that got a cited answer; it scores minus one, below a decline |

The set runs twice on the same base. Two runs more than 2 points apart are a failed run, reported and not averaged.
A stack whose answer model is scripted, or whose base has no embedder, records no score and says why (exit 2).

`python experiments/sample_base/proof.py --check [BASE_DIR]` needs no stack. It finds each question's `quote` in the
text of the document it names (pictures against the facts they are drawn from), the `answer` inside its quote, and each
unanswerable question's `absent` term in no document, so a wrong expected answer cannot enter the set.

## Today's score

Taken on a stack with `gpt-4.1-mini` answering and `text-embedding-3-small` embedding, develop at `359f80abe`, base
`kb_04c1455faeb7`, 49 of 49 documents indexed, `make kb-proof OPS_PORT_OFFSET=11000`:

| | Run 1 | Run 2 |
|---|---|---|
| Points | 32 | 31 |
| Correct answers | 26 of 30 | 25 of 30 |
| Correct citations | 26 of 30 | 25 of 30 |
| Correct declines | 8 of 10 | 8 of 10 |
| Confident wrong | 2 | 2 |
| Median / slowest seconds | 1.6 / 2.7 | 1.5 / 3.1 |

| Miss | Why |
|---|---|
| Four "how does work get from A to C" questions | The written answer names the parts, but the citations do not include page 2 of the architecture review, which holds the diagram |
| Two "who is the executive sponsor" questions | The agent answers with the project lead and cites the roster; no document names a sponsor |
| One "why" question in run 2 | Run to run variation of the written answer |

## Gotchas

| Trigger | What to do |
|---|---|
| `make kb-proof` prints "no score recorded: ... is scripted" | The stack answers on the fake provider; start it with a real `OPENAI_API_KEY` in `.env` and point `openai-local` at it (`make demo-model MODEL=gpt-5-mini`) |
| "no embedding model" | Add an alias of kind `embedding` named as `OPS_EMBEDDING_ALIAS` (text-embedding-3-small) in models-service, then rerun |
| The base's name already exists (409) | The name carries the time to the second; two runs in one second collide |
