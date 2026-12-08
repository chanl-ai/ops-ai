# Workflows with a review step

Status: current.

If some of your work needs both an agent's judgement and a person's signature (an agent can read a claim and say
whether it looks routine, but a person has to approve the payout), you can build a workflow in the console that asks
one of your agents a question, sends the run one of two ways depending on the answer, and stops for a person to decide
before anything final happens. You don't write any code, and the person who decides sees the agent's answer and the
run's details on a task before they choose.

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

The steps below add and connect the agent, If and review steps in the editor, and no use case has built that exact combination yet (see Limits). You need a published agent to ask. [Build an agent](build-an-agent.md) makes one. Your role must let you build
workflows, and the reviewer must be a different person if your team has turned on the two-person rule.

| Step | Where | Expected |
|---|---|---|
| Create the draft | **Agent Builder › Workflows**, **New workflow**. Give it a name and say what starts it in plain words, then **Create** | A draft opens on the canvas and its badge reads Draft. Nothing runs until you publish |
| Add the Agent step | **Add step** (or press N), search for Agent, then open its **Agent** field | The field lists your published agents. Pick one and write the prompt |
| List the answer's fields | In the Agent step's **Answer format**, list the fields the answer must have | The next step can pick those fields by name |
| Add the branch | **Add step**, search for If. Press **Use a field…**, pick a field from the agent's answer, then set the value it must match | The If has a True and a False path |
| Add the review | **Add step**, search for Human review. Drag a line from the If's True or False port to it, for the path that needs a person | The step's side panel opens, and its title and summary say what the reviewer will read |
| Finish the paths | **Add step**, search for End, and add one for each way the run can finish. Connect each path to one, then save | The draft is stored as the next version |
| Publish | **Publish**, then write a note to the reviewer and choose **Send for review** (the button reads **Publish** when your team does not review publishes) | If your team reviews publishes, the badge reads In review until a second person approves it in **Governance › Reviews**, then Live. Otherwise it reads Live at once |
| Run | **Start run**, with an input that makes the agent's answer match the If's value, so the run takes the review path | The run page shows each step with its input and output, and the run stops at the review |
| Decide | **Work › Human Tasks**, open the task and choose **Approve** or **Reject**, with a reason where the option asks for one | The run leaves the review by the path you chose and ends |

[Open a workflow step and pick a field](../edit-a-workflow-step.md) shows how to read a step's sheet and fill a setting
from an earlier step. [Workflow examples](../examples/workflows.md) show the same refund rule, the agent step and the
review as files that you can check and run from code.

Each step above is tested end to end. Building in forms and publishing through review are covered in [a builder designs a workflow in forms, publishes it through review and
runs it](../../usecases/agents-service/workflow-lifecycle-and-forms.md), and [a builder edits steps in a side
sheet](../../usecases/console/edit-steps-in-a-sheet.md). Running and deciding follow [a run shows its workflow
graph](../../usecases/console/run-on-the-canvas.md) and [a reviewer takes a workflow human task](../../usecases/agents-service/a-reviewer-takes-a-workflow-human.md).

## Expected result

A draft cannot start a live run: the Start run dialog offers only a test run until the version is live. After
publishing, a live run stops at the Human review and shows in **Human Tasks** with the time left before its deadline.
When the reviewer decides, the run page shows which steps passed, failed or were skipped, with each step's input and
output one click away.

## Writes inside the agent step

When the agent in a step reaches a tool that changes data, and your team has turned on **Ask before an agent changes
anything in an app** ([Hold a write for approval](approve-a-write.md)), the step stops and the write appears in **Human
Tasks** with what the agent had said so far. This needs the `agents_v2` feature flag, which makes the step run the
agent's own loop. When a reviewer approves, the step runs the agent's turn again and the write is sent once, even if
the agent had already made other writes before the pause. When a reviewer rejects, the step leaves by its error path with the
reviewer's reason, and the agent is not asked again. A step may stop for up to 20 reviews.

A run that waits on a review, its events and the decided review do not show what an app answered to writes that were
already sent. A helper agent's own held write cannot be decided from the step, so it takes the error path and tells you
to turn approval off for that helper's tools or run it from a chat.

## Without the review

Without the review step, the branch that the agent's answer picks runs to its end with no person involved. A wrong
answer then reaches the customer, and the record shows no one who could have stopped it.

## Limits

- No single test builds this whole workflow, with a Request trigger, an Agent step, an If on the agent's answer and a
  Human review. The parts are tested separately: building in forms, adding a Human review in the side panel, publishing
  through review, and running to a decision. The If step is tested in code through the
  [refund example](../examples/workflows.md#hold-a-refund-for-approval), but adding an If in the console
  has not been tested end to end yet.
- A new workspace publishes straight away. A second person reviews each publish only after a team admin turns on publish
  review, so your **Send for review** button may read **Publish**.
- The person who started the run may also decide its review, unless your team turns on the **Two-person rule** under
  **Settings › Govern › Policies › Approvals**. A team admin may decide their own request either way.
- Deciding a task is tested through the API. In the browser, only **Assign to me** on a waiting task is tested, so
  approving from the **Human Tasks** queue in the console is not yet covered by an end-to-end test.

## Next

<!-- site: cards -->
- **[Workflows](../workflows.md)**: The step types and the command line.
- **[Human tasks and approvals](../human-tasks.md)**: What the reviewer sees and decides.
- **[Card disputes](card-disputes.md)**: A full workflow with an agent and an approval.
