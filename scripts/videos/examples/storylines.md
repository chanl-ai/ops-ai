# Example storylines page

Status: current.

An example input for `make video-story`. Each series is one business job told by one person, as numbered steps that
each name a console screen in bold, and a whole-job line. The team, company and amounts are invented.

## 2. Automate a claim intake (team: Claims Operations, a fictional insurer)

The job: claim emails arrive all day with a form attached. Small claims should be checked and settled without anyone
retyping the form; large ones must wait for a person. The rule lives in the workflow, not in someone's memory.

Seed to write: a "Claim form" document type, a claims mailbox on the local mail server, a policy-wording knowledge
base, and a payout limit that the workflow's condition reads.

1. **Watch the mailbox.** In **Agent Builder › Channels**, connect the claims mailbox.
2. **Start the workflow.** **Agent Builder › Workflows › New workflow**, trigger **Email received** on that mailbox.
3. **Read the form.** Add a document step with the "Claim form" document type; the step pulls claimant, policy number,
   amount and incident date, each with the page it came from.
4. **Check the claim.** Add an agent step that checks the claim against the policy-wording knowledge base and drafts a
   decision with citations.
5. **Pause for a person.** Add a condition: above the payout limit, create a human task. Below it, write the case.
6. **Test before publishing.** **Test run** with a sample email; one step fails with a clear reason, the mapping is
   fixed, the run goes green.
7. **Publish and approve.** **Publish** asks a second person. They decide in **Work › Human Tasks**; the
   **Governance › Reviews** page lists the decision afterwards.
8. **Watch it run.** A real email arrives; the large claim appears in **Work › Human Tasks**, Maya approves it, and
   **Runs** shows every step with its input, output and time.

Whole-job take: an email in, a claim decided, a person asked only where the rule says.
