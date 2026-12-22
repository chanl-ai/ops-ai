# Definition page template

Status: current, pilot 2026-12-22. The shape every area and component definition page takes. The pages are listed in
the [definition index](README.md); the `ops-area-steward` agent reads one before a design and updates it after a merge.

A definition page tells a person changing an area or component what it already has, what is broken, what must not
break and what is planned. It is read from the code, never copied from older prose. Keep it under about 120 lines:
detail lives in the design and service pages it links to.

## Rules for every page

| Rule | Detail |
|---|---|
| Proof per claim | Each claim in "What works today" names the test (`file::test_name`), use case (`uc-NNN` and its status) or `file:line` that proves it. A claim with none is marked unproven |
| Ran or named | Say whether the named test was run at the checked commit or only read. A use case whose status is draft or red does not prove anything |
| Card per gap | Each row in "Known broken or missing" and "Planned" has a key (K1, P1, ...). This repository is public and refuses card ids, so the card map kept with the planning board maps every key to its open cards, or to no card |
| Guard per contract | Each row in "Must not break" names the test or check that fails when the contract breaks; a contract with no guard says unguarded |
| One owner per job | "Owns and does not own" names the neighbour that owns each job this part does not |
| Plain words | Sentence case headings, short sentences, `file:line` where a reader has to open the code |
| Last checked | The commit the page was checked against. A page older than its part's last merge is stale |

## The page

Copy everything below the line into `docs/architecture/definitions/<name>.md` (or the part's existing service page),
then fill it in.

---

```markdown
# <Name>

Status: current, checked <date> against commit <sha>. Area or component: <which>. Index: [definitions](README.md).

## What it is

<Two lines: what it does and who uses it. Link the deeper design page.>

## What works today

| Behaviour | Proof |
|---|---|
| <What a caller or person can do> | `<tests/test_x.py::test_name>` (run or read), `uc-NNN` (status), or `<file:line>` |
| <A claim with no proof> | Unproven |

## Known broken or missing

| Key | Gap |
|---|---|
| K1 | <What is wrong, with file:line> |

## Must not break

| Contract | Who relies on it | Guard |
|---|---|---|
| <Route, field, event, error code or rule> | <Named neighbour> | `<test or check>`, or unguarded |

## Owns and does not own

| Job | Owner |
|---|---|
| <A job this part does> | This part |
| <A job a neighbour does> | <Neighbour, with its page> |

## Planned

| Key | Change |
|---|---|
| P1 | <What is planned> |

## Last checked

Commit <sha> on <branch>, <date>. Tests run at that commit: <what ran and its result, or none>.
```
