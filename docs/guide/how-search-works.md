# How search works

Status: current.

If a question returns the wrong chunk, or nothing at all, it helps to know which part of the search decided that. A knowledge base searches by keywords and by meaning, joins the two lists, and can then ask a model to put the result in order. This page explains each step, the setting that changes it, and what the search cannot do.

The settings named here are on the base's **Settings** tab under **Search**, and the filters under **Filters**. The starting values are those of a base made with **Answers with sources**.

## Find why a question missed

<!-- site: steps -->
1. **Open the base's Test** and ask the question in the words your user used.
2. **Read which search found each chunk.** A chunk shows a score for keywords, for meaning, or for both. If one of the
   two did not run, the trace names it and gives the reason.
3. **Open Matched, not returned** when a chunk you expected is missing. Each row gives the reason, such as a score under
   its floor or a document that already gave as many chunks as it may.
4. **Change one setting for this run**, such as a floor, and ask again. The base keeps its own settings until you save.

| What you see | Likely cause | What to try |
|---|---|---|
| Nothing comes back, and the document holds the answer | The question shares too few words with it, and is not close enough in meaning | Lower **Keyword floor** or **Meaning floor** |
| Only keyword scores appear | Search by meaning did not run | Read the reason in the trace, then [set the embedding model](../deploy/install.md#set-the-embedding-model) |
| The right chunk comes back, but low in the list | Other chunks share more words with the question | Turn on **Rerank**, or raise **Weight toward meaning** |
| One long document fills the list | Several of its chunks match | Lower **Chunks from one document** |
| The chunks are called weak matches | None of them scored high enough to answer | Check that the base holds the answer, then lower **Keyword score that answers** or **Meaning score that answers** |

## The steps of one search

```mermaid caption="One search: keywords and meaning run side by side, their lists are joined, a model can reorder them, and the limits are applied last"
flowchart TD
  A[Question] --> B[Keyword search]
  A --> C[Meaning search]
  B -->|Above its floor| D[Joined list]
  C -->|Above its floor| D
  D --> E[Rerank, when on]
  E --> F[Limits applied]
  F --> G[Chunks returned]
```

A base with **Rewrite the question** on first has a model reword the question, and both searches use the new wording.

### Keyword search

Keyword search follows English rules, through PostgreSQL's full-text search or, on SQL Server, a table of each chunk's words. Common words such as "the" and "is" are ignored, and endings are removed, so "withdrawals" finds "withdrawal".

A chunk's keyword score is the share of the question's words it holds. A chunk with three of a question's four words scores 0.75. A question with more than six words is scored as if it had six, so a long question does not push every chunk under the floor. When a question has two or more words that count, a chunk must hold at least two of them.

Chunks under the **Keyword floor**, 0.5 to start with, are dropped.

### Meaning search

Each chunk is turned into a list of numbers, called an embedding, by the embedding model of your installation. The question is turned into one the same way, and the search finds the chunks whose numbers are closest. This finds a chunk that says "notice period" for a question about "how long before I can leave".

Chunks under the **Meaning floor**, 0.38 to start with, are dropped. That value was measured on OpenAI's text-embedding-3 models. Another model spreads its scores differently, so test the floor with your own questions after you change the model.

### How the two lists are joined

The two scores measure different things, so they are not added together. The search uses each chunk's place in each list: the first place counts most, and a chunk found by both searches gains from both. This method is known as reciprocal rank fusion, and it uses the usual constant of 60.

**Weight toward meaning**, 0.6 to start with, decides how much each list counts. At 0 only keywords count, and at 1 only meaning does. A document marked **Verified** and not past its review date is raised slightly.

### Rerank

With **Rerank** on, a model reads the best chunks and scores each from 0 to 10 for how well it answers the question. The chunks then follow that order, and any under **Lowest rerank score** are left out. A chunk under its floor is read too, and comes back only when it scores 6 or more. The model reads the first 2,400 characters of a chunk.

**Test**, the command line and the query route score 20 chunks, or as many as the base returns if that is more. An agent's search has less time, so it scores twice the number of chunks it returns. If the model is too slow or cannot answer, the chunks keep the joined order.

### Limits and weak matches

The search returns at most **Chunks returned**, 8 to start with, and at most **Chunks from one document**, 3 to start with. If two documents in a base hold the same text, only one of them answers.

A chunk can pass a floor and still not answer the question. When no chunk reaches **Keyword score that answers** (0.65) or **Meaning score that answers** (0.45), the search says it found only weak matches. After a rerank, the lowest rerank score decides this instead. An agent that searches while it writes its reply is told the same, and to answer from a weak match only when the chunk states the answer. It is not told this about the chunks found for your message itself, because a message can also be a request, such as a booking.

## What search cannot do

| Limit | What it means for you |
|---|---|
| No typo correction in keyword search | "witdrawal" does not match "withdrawal". Search by meaning may still find it |
| No phrase search | Quotation marks have no effect. The words are matched separately |
| Rare words count the same as common ones | In "Form K-17 fee", the form's number weighs no more than "fee". Rerank helps here |
| No synonym list | Keyword search does not know that "leave" and "holiday" can mean the same. Search by meaning often does |
| English word endings only | In other languages a word matches mostly in the form it is written, so rely on search by meaning with a model that covers your language |
| No vector index on SQL Server | Both searches run there. Search by meaning compares the question with every chunk you may read, and its speed on a large base is not measured yet ([Azure SQL](azure-sql.md)) |

## Check for a real embedding model

A trial installation can run on scripted models, which return made-up numbers. Search by meaning then runs without finding anything useful, so check it before you judge a base.

<!-- site: steps -->
1. **Open Settings › Model aliases** and look at the embedding alias. It should name your provider's embedding model.
2. **Add a page to a test base** that says "Staff may carry over five days of annual leave."
3. **Open Test and set the search mode to Meaning**, then ask "How much unused holiday can I keep for next year?"

The page should come back with a meaning score, although it shares almost no words with the question. If it does not, the model is scripted, or the chunks are not embedded yet. The base's **Settings** tab says when search uses keywords only, and why.

## Next

<!-- site: cards -->
- **[Knowledge](knowledge.md)**: Set up a base, its sources and all its settings.
- **[Tune and retire a knowledge base](use-cases/tune-and-retire-a-knowledge-base.md)**: Turn on rerank and rewrite, and read the trace.
