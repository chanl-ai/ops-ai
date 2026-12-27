# Tune knowledge search

Status: current.

If a knowledge base returns the wrong page for a question (for example, a teller asks "how late can money leave" and the
search returns the wire fees page instead of the cutoff time, because the question shares no words with the cutoff
page), this guide shows you how to change how the base searches, see the effect on a real question, and later retire
the base without leaving an agent pointing at it. You do this in the console, or with the command line when you want a
record you can repeat.

Two of the base's settings help here. Rerank has a model reorder the closest matches by how well they answer the
question, and a new base starts with it on. Question rewrite turns a loosely worded question into better search terms
before the search runs, and a new base starts with it off. Each search then shows you what was done to the question.

Rerank shapes the **Test** sheet, `opsai kb search`, the query route, and what an agent or a workflow retrieves.
When you no longer need a base, deleting it first tells you which agents still use it.

## The plan

<!-- site: steps -->
1. **Search the base with both settings off**, to see the plain result.
2. **Turn on rerank**, so a model scores the best passages from 0 to 10 and the passages follow its order.
3. **Turn on question rewrite**, with an instruction, so a loosely worded question is rewritten before it searches.
4. **Retire the base**, which means deleting it, when nothing should use it any more.

## Try it

You need to be a builder or admin of the team that owns the base, and the base needs at least two pages, for example one on wire fees and one on the wire cutoff time.
[Answer questions from your documents](answer-from-documents.md) shows how to make one. Rerank and rewrite both call a chat model, so a
model alias must exist for them ([Models](../models.md)).

| Step | Where | Expected |
|---|---|---|
| Search with both off | **Data Gateway › Knowledge bases**, open the base, then **Settings**, **Search**. A new base has **Rerank** on, so switch it off and save. Open **Test** and ask "how late can money leave", then "domestic wire" | Passages come back, possibly with the fees page first, and the trace shows neither a rerank nor a rewrite. On a base started from **Answers with sources** or **Fewer, safer answers**, an answer the base writes from those passages appears above them |
| Turn on rerank | **Settings**, **Search**: switch **Rerank** on and name a **Model alias** (leave it empty to use your installation's default model), then save. Ask "domestic wire" again | The trace reads "A model re-ordered 8 passages", for example, and names the model. It shows a **Model score** column from 0 to 10, and the page that best answers the question is first |
| Turn on rewrite | **Settings**: switch **Rerank** off so you see the rewrite on its own, switch **Rewrite the question** on, fill **Rewrite instruction**, save. Ask "how late can money leave" | The trace lists the question as asked and as searched (for example "domestic wire cutoff"), and the cutoff page comes first |
| Retire the base | The base's page menu or the list row, **Delete** | If an agent uses the base, the dialog names it and keeps **Delete** off until you type the base's name. A source another base reads stays, and a source that is syncing refuses the delete until its run ends |
| Check | Open the **Knowledge bases** list | The base is gone from the list, and searching it by id from the command line returns not found. The documents and pages added to it no longer count as in use, so you can delete their files in Files |

From the command line, with the base's id in `$KB`:

```bash
opsai kb set "$KB" --rerank off
opsai kb search "$KB" "domestic wire"
opsai kb set "$KB" --rerank on --query-model default
opsai kb search "$KB" "domestic wire"
opsai kb set "$KB" --rerank off --rewrite rewrite --rewrite-instructions "Use the bank's payment terms."
opsai kb search "$KB" "how late can money leave"
opsai kb delete "$KB"
```

Each `search` prints the answer the base writes, then one line per passage. With `--json` it also prints a `rerank` or `rewrite` entry when that setting ran. `--query-model` names the
model alias, and `default` uses your installation's default. `--rewrite rewrite` turns on the one rewrite mode. A mode
that doesn't exist, such as `expand`, is refused with `invalid_retrieval`.

Each step is tested end to end in [turn on rerank and query rewrite](../../usecases/knowledge/rerank-and-rewrite.md) and [make, fill,
ask and retire a base](../../usecases/knowledge/knowledge-base-end-to-end.md).

## Expected result

With rerank on, the first passage follows the model's scores and the trace says the results were reranked. With rewrite on, every
search shows the question twice, as the person asked it and as the base searched it. Once you delete the base, it no
longer appears in the list. Its sources and their items are kept.

## Without these settings

Without these settings and their trace, a wrong first passage has no explanation and nobody can tell whether the
wording or the base is at fault. If you delete a base without reading the dialog, an agent that relied on it loses that source and may give thinner answers than you expect.

## Limits

- Only rerank and rewrite are tested end to end. The other search settings under **Settings**, such as passage size, the
  number of passages returned and the minimum scores, have no test showing that a change takes effect on the next answer.
- Nothing yet scores answers against a set of questions with known answers, so a drop in accuracy after you change a
  setting can go unnoticed.
- Deleting a base is tested as far as the base disappearing and the dialog naming the agents that use it. It is not yet
  tested that those agents stop using the base afterwards, or that they carry on answering from their other knowledge
  bases.
- Rerank and rewrite each make a model call on every search, and rerank scores the top 20 passages. The written answer is one more model call per question in **Test** and on the query route. When no model can write it, the passages come back with the reason.
- Rerank waits 6 seconds for the model. When the model is slower or cannot answer, the passages keep the order the
  search gave them, and the trace says "The search order was kept" with the reason. A passage's score is remembered
  for 30 days by default, so the same question over the same passages does not ask the model again. A different model
  scores them again.
- An agent's or a workflow's search reranks too, with less time: up to twice the number of passages the bases return,
  within the whole search's wait of at most 4 seconds. To tune what an agent sees, you can also change **Keyword floor**,
  **Meaning floor** and **Passages returned** under **Settings › Search** ([Knowledge](../knowledge.md#settings)).

## Next

<!-- site: cards -->
- **[Knowledge](../knowledge.md)**: Sources, search settings and presets.
- **[Agents](../agents.md)**: Give an agent a knowledge base.
