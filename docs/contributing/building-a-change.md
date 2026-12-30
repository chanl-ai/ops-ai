# Building a change

Status: current.

The rules every agent and contributor follows while building a change. They live on this page only; a card, a brief
or a guide links here and does not copy them. Code and architecture rules are in
[engineering standards](../architecture/engineering-standards.md); its
[By level](../architecture/engineering-standards.md#by-level) section says what to read for the size of your change.

## Four rules

1. Before changing anything, confirm what to build. Restate the acceptance criteria in your own words. If the card
   or request does not state them, or they can be read two ways, ask the product owner one question and wait for the
   answer. Do not guess and build.
2. A change is written once, reviewed once and fully tested once.
3. Code state lives in GitHub and work state lives on the board. Keep no other record of status.
4. One agent writes code in a lane; every other agent advises.

## Do and never

| Do | Never |
|---|---|
| Write the failing test first and keep its red output | Hand over or push with a red or unrun test |
| Run the touched tests and the affected use cases before review | Rerun CI hoping for green; read the first error line instead |
| Fix the same problem everywhere it occurs | Change files the task does not name |
| Keep one job per pull request; put unfinished work behind an off switch | Bundle several jobs in one pull request |
| Say in one line what other lanes must know when you hand back | Weaken, skip or delete a test to make it pass, or add a check that cannot fail |
| Ask a stronger model on a merge conflict | Use the cloud box to debug |

## Limits per pull request

| Limit | Value |
|---|---|
| CI runs | 3 |
| Review rounds | 2 |

When one of these limits is reached, stop and hand the work back with the output line that shows where it stands.

A pull request's size depends on the work. At 400 changed lines, split the pull request if the work allows; if it is one piece, say in the body why. This is a prompt to split, not a limit, and it is not a stop.

A rule is deleted from this page when a check enforces it. Code and architecture rules are in
[engineering standards](../architecture/engineering-standards.md).
