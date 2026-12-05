---
name: ops-debug
description: Find the root cause of any red: a service that is down, a failing test, use case, CI job or review finding. Check service health first, then for a code bug reproduce it, read every line of the failure, name the cause at file:line with a confidence, say what design let it in, sweep for siblings, write the failing test first, and fix it in the owning layer. End with an RCA block. Use on any red before editing code.
allowed-tools: Bash(make *) Bash(uv run *) Bash(python3 *) Read Grep Glob
---

# ops-debug

<!-- Generated from `docs/guide/skills/ops-debug.md` by `scripts/agent_skills.py`; change the page, not this file. -->

Make targets: make health, make logs, make ports, make restart.

## When to use it

Something in the stack answers an error, hangs or is down, or a test, use case, CI job or review finding is red.
No code edit comes before the steps below that apply.

## Service health

Do this first when a page, target or service fails. If the stack is healthy, go to "A code bug".

1. `make health` shows every service, its port, its state and who owns the listener; a DOWN row or a listener owned by
   another process names the problem.
2. `make logs SVC=<service> FOLLOW=0` prints a service's log (`.logs/<service>.log`); the worker is `SVC=worker`.
3. `make ports` prints the stack's ports and where its state lives; one stack runs per machine, and `make health` names who holds a busy port.
4. `make restart SVC=<service>` migrates and restarts one service; `make up` restarts whatever runs code older than the
   checkout.
5. A model call that fails: `make demo-model MODEL=fake` puts the agents back on the fake model.

A stack running code older than the branch gives false reds: merge `origin/develop` into the branch and restart before
reading any failure as a bug.

## A code bug

Work the steps in order. A step you cannot finish stops the work: no fix is written on a guess.

1. **Reproduce.** Run the one test, use case or request that fails, on the branch merged with `origin/develop`, and
   keep the command. A red you cannot reproduce is not yet understood: say so and hand off (see the end).
2. **Read every line of the failure.** The whole assertion, traceback, log and response body, not the last line. Note
   each file:line the failure names and what each says.
3. **Name the cause at file:line, with a confidence.** One sentence: "`<file>:<line>` does X where the rule needs Y."
   Give a confidence (high, medium, low) and the evidence for it: a read of the code, a probe, a log line. A symptom
   ("the list is empty") is not a cause.
4. **Say what design let it in.** The missing rule, check, type or test that would have refused the fault: a standards
   rule id from `docs/architecture/engineering-standards.md`, a service page invariant, or "none, and this is the
   rule". This is the part that stops the next one.
5. **Find the siblings** with the `ops-fix-the-class` skill: name the fault as a rule, sweep the repo for the same
   shape, list every hit with file:line, and find the one owner of the job.
6. **Write the failing test first.** One test through the public seam, seen failing for the reason in step 3, committed
   alone before the fix. When an existing test already fails for that reason, extend it and add none.
7. **Fix it in the owning layer.** The cause once, in the layer that owns the job, with every sibling moved onto it.
   Run the touched tests green, then end the commit with a `Siblings:` trailer.

Do not widen a limit, reword a message, retry the call, or add a guard at one call site in place of a cause.

## The RCA block

End every fixed bug with this block, pasted in the pull request body or the card:

```text
RCA:
- Symptom: <what was seen, with the failing command or URL>
- Cause: <file:line and one sentence> (confidence: high|medium|low)
- Design gap: <what rule, check or test would have refused it>
- Siblings: <n fixed via <owner>, or none, searched <pattern>>
- Test: <the failing test, seen red for this cause>
- Fix: <the change, in the owning layer>
```

## When to hand off

Hand the red to the `ops-triage` agent (fresh eyes) when the cause is not plain after step 3 (confidence low, two
plausible causes, or a cause outside your layer), and on a second red on the same check after a fix. Give it the
reproduction command and the steps so far; do not try a third guess.

## Proof

```bash proof
make up DEMO_MODEL=fake || true
make health
make ports
make logs SVC=agents FOLLOW=0 | tail -5
```
