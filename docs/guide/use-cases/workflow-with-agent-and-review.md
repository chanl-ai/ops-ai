# Build a workflow with an agent, a branch and a person's review

Status: current.

You can build a workflow in the console that asks one of your agents a question, sends the run one of two ways
depending on the answer, and stops for a person to decide before anything final happens. You do not write code, and
the person who decides sees the facts on a task.

## Work that needs judgement and a signature

Some of your work needs both. An agent can read a claim and say whether it looks routine, but a person has to approve
the payout. If you build it as one long agent conversation, the agent decides the route on its own and you cannot show
later which path a given claim took. If you hand the agent's answer to a colleague by email, nobody can show which
version of the process they were following.

A workflow keeps the order fixed. The agent answers, a branch reads the answer, and a review step stops the run until a
named person decides. The run keeps the version it started on, so each decision stays tied to the process that asked
for it.

## The plan

<!-- site: steps -->
1. **Create a draft** with a name and a note on what starts it.
2. **Add the steps**: an Agent step, an If on the agent's answer and a Human review on the branch that needs a person.
3. **Publish it.** If your team asks for a review of every publish, a second person approves the version first.
4. **Run it and wait.** The run stops at the review.
5. **Decide.** The reviewer approves or rejects, and the run carries on by the path they chose.

## Try it

You need a published agent to ask. [Build an agent](build-an-agent.md) makes one. Your role must let you build
workflows, and the reviewer must be a different person if your team has turned on the two-person rule.

| Step | Where | Expected |
|---|---|---|
| Create the draft | **Build › Workflows**, **New workflow**. Give it a name and say what starts it in plain words, then **Create** | A draft opens on the canvas and its badge reads Draft. Nothing runs until you publish |
| Add the Agent step | **Add step** (or press N), search for Agent, then open its **Agent** field | The field lists your published agents. Pick one and write the prompt |
| Give the answer a shape | In the Agent step's **Answer format**, name the fields the answer must have | The next step can pick those fields by name |
| Add the branch | **Add step**, search for If. Press **Use a field…** and pick a field from the agent's answer | The If has a True and a False path |
| Add the review | **Add step**, search for Human review. Connect it to the path that needs a person | The step's sheet opens, and its title and summary say what the reviewer will read |
| Save | Fill in the End steps for each path, then save | The draft is stored as the next version |
| Publish | **Publish**, then write a note to the reviewer and choose **Send for review** (the button reads **Publish** when your team does not review publishes) | The badge reads In review until a second person approves it, then Live |
| Run | **Start run**, with an input that sends the run down the review path | The run page shows each step with its input and output, and the run stops at the review |
| Decide | **Work › Human Tasks**, open the task and choose **Approve** or **Reject** with a reason | The run leaves the review by the path you chose and ends |

[Open a workflow step and pick a field](../edit-a-workflow-step.md) shows how to read a step's sheet and fill a setting
from an earlier step. [Workflow examples](../examples/workflows.md) show the same refund rule, the agent step and the
review as files that you can check and run from code.

The steps above follow two worked use cases: [a builder designs a workflow in forms, publishes it through review and
runs it](../../usecases/agents-service/workflow-lifecycle-and-forms.md), and [a builder edits steps in a side
sheet](../../usecases/console/edit-steps-in-a-sheet.md). Running and deciding follow [a run shows its workflow
graph](../../usecases/console/run-on-the-canvas.md) and [a reviewer takes a workflow human task](../../usecases/agents-service/a-reviewer-takes-a-workflow-human.md).

## What success looks like

A draft cannot start a live run: the Start run dialog offers only a test run until the version is live. After
publishing, a live run stops at the Human review and shows in **Human Tasks** with the time left before its deadline.
When the reviewer decides, the run page shows which steps passed, failed or were skipped, with each step's input and
output one click away.

## What skipping the review costs

Without the review step, the branch that the agent's answer picks runs to its end with no person involved. A wrong
answer then reaches the customer, and the record shows no one who could have stopped it.

## Limits

- No single use case builds the whole workflow described here, with a Request trigger, an Agent step, an If on the
  agent's answer and a Human review. The use cases above prove the parts: building in forms, adding a Human review in
  the step sheet, publishing through review, and running to a decision. The If step is proved in code by the
  [refund example](../examples/workflows.md#hold-a-large-refund-for-a-persons-decision), and no use case adds an If in the console.
- A new workspace publishes at once. A second person reviews each publish only after a team admin turns on publish
  review, so your **Send for review** button may read **Publish**.
- The person who started the run may also decide its review, unless the team turns on the two-person rule under
  **Settings › Approvals**. A team admin may decide their own request either way.
- The decision itself is proved through the API. The console walk of approving a task from the queue was retired
  when the earlier engine's runs left the console, so only **Assign to me** on a waiting task is walked in the browser.
