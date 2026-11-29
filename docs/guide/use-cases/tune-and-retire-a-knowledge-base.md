# Tune a knowledge base's search, then retire it

Status: current.

You can change how a knowledge base searches, see the effect on a real question, and later retire the base without
leaving an agent pointing at it. You do this in the console, or with the command line when you want a record you can
repeat.

## A search that finds the wrong page

Your payments team has a base with a page on wire fees and another on the wire cutoff time. A teller asks "how late can
money leave" and the search returns the fees page, because the question shares no words with the cutoff page. The
teller then acts on the wrong answer, and nobody can tell from the reply why that page came first.

Rerank and question rewrite are two settings of the base that address this, and each search then shows what was done to
the question. When a base is no longer needed, retiring it tells you which agents cite it first.

## The plan

<!-- site: steps -->
1. **Search the base as it is**, with both settings off, to see the plain result.
2. **Turn on rerank**, so a model scores the best pieces from 0 to 10 and the pieces follow its order.
3. **Turn on question rewrite**, with an instruction, so a loosely worded question is rewritten before it searches.
4. **Retire the base** when nothing should use it any more.

## Try it

You need to be a builder or admin of the team that owns the base, and the base needs at least two pages in it.
[Answer questions from your documents](answer-from-documents.md) makes one. Rerank and rewrite call a chat model, so a
model alias must exist for them ([Models](../models.md)).

| Step | Where | Expected |
|---|---|---|
| Search with both off | **Data › Knowledge bases**, open the base, then **Test**. Ask "domestic wire" | Passages come back, and the trace shows neither a rerank nor a rewrite |
| Turn on rerank | The base's **Settings** tab, **Search**: switch **Rerank** on and name a **Model alias** (empty uses the installation's default), then save. Ask "domestic wire" again | The trace says Reranked, shows a **Reranked** column scored 0 to 10, and the best page is first |
| Turn on rewrite | **Settings**: switch **Rerank** off and **Rewrite the question** on, fill **Rewrite instruction**, save. Ask "how late can money leave" | The trace lists the question as asked and as searched ("domestic wire cutoff"), and the cutoff page comes first |
| Retire the base | The base's page menu or the list row, **Delete** | If an agent cites the base, the dialog names it and keeps **Delete** off until you type the base's name |
| Check | Open the **Knowledge bases** list | The base is gone, and asking for it by id returns not found |

From the command line, with the base's id in `$KB`:

```bash
opsai kb set "$KB" --rerank on --query-model default
opsai kb search "$KB" "domestic wire"
opsai kb set "$KB" --rerank off --rewrite rewrite --rewrite-instructions "Use the bank's payment terms."
opsai kb search "$KB" "how late can money leave"
opsai kb delete "$KB"
```

Each `search` prints the passages and, when a setting ran, a `rerank` or `rewrite` entry. A rewrite mode that does not
exist, such as `expand`, is refused with `invalid_retrieval`.

The steps follow [turn on rerank and query rewrite](../../usecases/knowledge/rerank-and-rewrite.md) and [make, fill,
ask and retire a base](../../usecases/knowledge/knowledge-base-end-to-end.md).

## What success looks like

With rerank on, the first passage follows the model's scores and the answer says it was reranked. With rewrite on, every
search shows the question twice, as the person asked it and as the base searched it. After you retire the base, it no
longer appears, and the agents that cited it keep answering from their other knowledge bases. The base's sources and
their items are kept.

## What skipping it costs

Without these settings and their trace, a wrong first passage has no explanation and nobody can tell whether the
wording or the base is at fault. If you delete a base without reading the dialog, an agent that relied on it answers from
less than you expect.

## Limits

- Only rerank and rewrite have a use case. The other search settings in **Settings**, such as piece size, pieces
  returned and the floors, have no use case proving that a change applies on the next answer.
- No use case scores answers against questions with known answers, so a drop in accuracy after a change goes unseen.
- Retiring a base is proved as far as the base disappearing and the dialog naming the agents that cite it. No use case
  proves that an agent stops citing the base afterwards.
- Rerank and rewrite spend model calls on every search. Rerank scores the best 20 pieces.
