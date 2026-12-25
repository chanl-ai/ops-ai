# A cleaned page keeps a sentence that starts like boilerplate

Status: passing. Id: `uc-1203`. Service: `kb-service`. Layers: api.

Short title: A cleaned page keeps a sentence that starts like boilerplate

## Story

As a builder at a clinic group, I want cleaning to remove a copyright notice or a share prompt without removing a
sentence that happens to open with the same word, so that a term of a contract is not missing from an answer.

## People

| Person | Role | Does what |
|---|---|---|
| The builder | builder | Makes the knowledge base and the source, syncs it, opens each document's pieces and searches the base |
| The security admin | admin of the Security team | Allows the site's host before the first sync |

## In this example

In this example we will crawl one page of terms: a sentence that opens with Copyright, a finance rule written with
less-than and greater-than signs, a bare copyright notice and a share prompt, all inside the main content. It assumes
the website plugin is on for the team and the site's host is allowed. A website source's split removes boilerplate
lines and leftover markup.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a website source, whose split cleans boilerplate lines, and the page is indexed | api | 1 | 1 |
| S2 | A sentence that opens with Copyright is indexed whole | api | 2 | 2 |
| S3 | A comparison written with < and > is indexed whole | api | 3 | 3 |
| S4 | The bare copyright notice and the share prompt are not indexed | api | 4 | 4 |
| S5 | A search for the sentence returns it | api | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` |
| kb-service, files-service, documents-service and tools-service | `website()` in `lib/html_pages.py`, on the run's own ports and database |
| The website plugin | The plugins checkout beside this one, or `OPS_PLUGINS_REPO` |
| A site to crawl | `lib/fake_help_site.py` serves the pages on https; a security admin allows its host first |

Run: `make usecase-test UC=uc-1203 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a website source over the site's `/terms/` page and sync it | The document is indexed, and the source's split lists `clean` |
| 2 | Open the document's pieces | "Copyright in a commissioned design passes to the client on final payment." is there |
| 3 | Read the same pieces for the rule | "Approve when rate < 5 and term > 3 years" is there, signs and all |
| 4 | Read the same pieces for the boilerplate | Neither "Copyright 2026 Northgate Clinics" nor "Share this page"; the page's first paragraph is there |
| 5 | Search the base for who holds copyright in a commissioned design | A passage from the page holding the whole sentence |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1203-api.py` | passing |

The pages are crawled by a website source, which removes page furniture and keeps the main content only by default.
The checks read what was indexed from `GET /v1/items/{id}` (`detail.chunks`) and from `POST
/v1/knowledge-bases/search`. No model is called. The page writes the signs as `&lt;` and `&gt;`.

## Non-vacuous check

Steps 2 and 3 fail when any line opening with a boilerplate word is dropped and any text between the two signs is
removed as a tag. Seen failing by reading the same page with the reader as it was before the fix: the Copyright
sentence was not indexed and the rule read "Approve when rate 3 years". Step 4 is the pair: the short notice and the
share prompt must still go.
