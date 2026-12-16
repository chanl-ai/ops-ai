# Skill examples

Status: current.

If several of your agents follow the same procedure, such as handling returns, a skill lets you write it once, with a
line that says when it applies, and attach it to every agent that should follow it. A reviewer can then read the
procedure in one place and see which version each agent follows. These examples write a skill, attach it to an agent and
pick it for one reply.

## The plan

<!-- site: steps -->
1. **Write and publish the skill.** Give it a name, a line saying when it applies, and the procedure.
2. **Attach it to an agent**, pinned to a version, and publish the agent again.
3. **Pick it for one reply** when a person already knows which procedure they want.

Connect first: see [Connect once](README.md#connect-once). The examples
use the agent from [Agent examples](agents.md#define-an-agent-in-a-file).

## Surface support

| Task | Python | TypeScript | Command line |
|---|---|---|---|
| List and read skills | built | built | built |
| Write and publish a skill | built | built | built |
| Attach a skill to an agent | built | built | built |
| Attach a skill at a version you choose | built, by API operation name | built, by API operation name | not built |
| Pick a skill for one reply | built | built | built |
| Skills that run step by step | built | built | built |

"By API operation name" means the SDKs have no short verb for attaching a skill at a version you choose, so you call
the operation under `ops.raw` with the name the API reference gives it. The first example below also writes the skill
that way; [Manage skills](#manage-skills) shows the shorter calls.

## Write a skill

When several agents should handle a return the same way, copying the procedure into each agent's instructions means
fixing it in several places later. Write it as a skill instead. A skill suits any procedure that more than one agent
follows, or one you want to version and review on its own.

```python
from ops_ai import OpsAI

ops = OpsAI.from_login()

skill = ops.raw.agents.skills_create({
    "name": "Return checklist",
    "useWhen": "A customer wants to return an item.",
    "loading": "on_match",
    "instructions": (
        "1. Ask for the order number.\n"
        "2. Check the purchase date is within 30 days.\n"
        "3. Ask whether the customer has the receipt.\n"
        "4. Never promise a refund for a sale item."
    ),
    "inputs": [{"name": "order_number", "description": "The order being returned"}],
})
published = ops.raw.agents.skills_request_publish(skill["id"], {"note": "First version"})
print(skill["id"], published["status"], published["publishedVersion"])
```

```ts
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = OpsAI.fromLogin();

const skill = await ops.raw.agents.skills_create({
  body: {
    name: 'Return checklist (TypeScript)',
    useWhen: 'A customer wants to return an item.',
    loading: 'on_match',
    instructions:
      '1. Ask for the order number.\n' +
      '2. Check the purchase date is within 30 days.\n' +
      '3. Ask whether the customer has the receipt.\n' +
      '4. Never promise a refund for a sale item.',
    inputs: [{ name: 'order_number', description: 'The order being returned' }],
  },
});
const published = await ops.raw.agents.skills_request_publish({ path: { skill_id: skill.id }, body: { note: 'First version' } });
console.log(skill.id, published.status, published.publishedVersion);
```

On the command line, `opsai skills apply` creates a skill from a file, as shown under [Manage skills](#manage-skills). The commands below list and read skills.

```bash
opsai skills list --search "Return checklist"
SKILL=$(opsai skills list --search "Return checklist" --json | jq -r '.[0].id')
opsai skills show "$SKILL"
```

| Field | What it does |
|---|---|
| `name` | The skill's name. A team uses each name once |
| `ownerTeam` | The id of the team that answers for the skill. It must be one of the `ownerTeams` that `GET /v1/skills/options` lists, each with its name. When it is left out, the skill belongs to the team you act in. A team you may not create skills in is refused with 400 `unknown_owner_team`. Reads return the id and `ownerTeamName` |
| `useWhen` | One line that says when the skill applies. The agent reads it to decide whether to load the skill |
| `loading` | `on_match` loads the skill when a request matches `useWhen`. `always` puts it in every reply |
| `instructions` | The procedure the agent follows. Required |
| `inputs` | Named values a person gives when they pick the skill |
| `toolIds`, `knowledgeBases` | Tools and knowledge bases the skill needs |
| `refusal` | What the agent says when the skill tells it to refuse |

## Attach a skill to an agent

A published skill does nothing until an agent holds it, so attach it once it is published. The agent keeps the
version you attach, and a later version of the skill reaches the agent only when you attach that version. Attaching
changes the agent's draft, so publish the agent again afterwards.

```python
agent = next(a for a in ops.agents.list(search="Returns helper") if a["name"] == "Returns helper")

held = ops.raw.agents.agents_skills_attach(agent["id"], skill["id"], {"version": published["publishedVersion"]})
ops.agents.publish(agent["id"], note="Uses the return checklist")
for pin in held["pins"]:
    print(pin["name"], pin["pinnedVersion"], pin["loading"])
print(held["limits"])
```

```ts
let agent;
for await (const a of ops.agents.list({ search: 'Returns helper (TypeScript)' })) agent = a;

const held = await ops.raw.agents.agents_skills_attach({
  path: { agent_id: agent.id, skill_id: skill.id },
  body: { version: published.publishedVersion },
});
await ops.agents.publish(agent.id, 'Uses the return checklist');
for (const pin of held.pins) console.log(pin.name, pin.pinnedVersion, pin.loading);
console.log(held.limits);
```

The answer lists the skills the agent holds and the limits: how many skills an agent may hold, how many it may load
in one reply, and how much text they may add.

To attach the skill at its current published version, and to give the agent the tools and knowledge bases the skill
names in the same step, use the short verb instead. It saves a new draft of the agent, so publish the agent again.

```python
ops.agents.add_reference(agent["id"], "skill", skill["id"])
```

```ts
await ops.agents.addReference(agent.id, 'skill', skill.id);
```

```bash
opsai agents add-reference <agent-id> skill "$SKILL"
```

If the agent already holds the skill, the call returns `added: []` and saves nothing. If the skill is not published, the
call is refused with 422 `not_published`.

## Pick a skill for one reply

The agent loads a skill when it judges that the request matches. When a person already knows which procedure they
want, they can pick it instead of relying on that judgement, and pass the values it needs. The pick applies to that
one reply.

```python
thread = ops.chat.start(agent["id"])
events = list(ops.chat.say(thread["id"], "I want to return my boots.", skill=skill["id"], inputs={"order_number": "1182"}))

message = events[-1]["message"]
for used in message["skills"]:
    print(used["name"], used["version"], used["how"], used["inputs"])
```

```ts
const thread = await ops.chat.start(agent.id);
const events = await ops.chat.say(thread.id, 'I want to return my boots.', { skill: skill.id, inputs: { order_number: '1182' } });

for (const used of events.at(-1).message.skills) console.log(used.name, used.version, used.how, used.inputs);
```

```bash
opsai chat say --agent "Returns helper" --skill "$SKILL" --input order_number=1182 -m "I want to return my boots."
```

Each reply records the skills it used. `how` is `picked` when a person chose the skill, and the record keeps the
skill's version and the inputs it was given.

## Manage skills

Skills have their own verbs in both SDKs and on the command line, so you can keep a skill in a file and apply and
publish it the way you do an agent.

```python
skill = ops.skills.create({"name": "Return checklist", "instructions": "..."})
ops.skills.save_draft(skill["id"], {"instructions": "..."}, note="Adds the receipt step")
ops.skills.publish(skill["id"], note="Adds the receipt step")
ops.skills.references("refund", for_skill=skill["id"])
```

```ts
const skill = await ops.skills.create({ name: 'Return checklist', instructions: '...' });
await ops.skills.saveDraft(skill.id, { instructions: '...' }, { note: 'Adds the receipt step' });
await ops.skills.publish(skill.id, 'Adds the receipt step');
await ops.skills.references('refund', skill.id);
```

```bash
opsai skills apply return-checklist.yaml --note "Adds the receipt step"
opsai skills publish <id> --note "Adds the receipt step"
opsai skills export <id> --format yaml
opsai skills references <id> --search refund
```

| Verb | What it does |
|---|---|
| `create`, `save_draft` / `apply` | Create a skill, or save a new draft of the skill a file names by id, slug or name |
| `publish` | Ask to publish the newest draft. A skill that cannot be published is refused, and the error names each problem |
| `export` | Print a stored skill as a file `apply` reads |
| `references` | Search what the skill's text may mention: tools, knowledge bases, other skills, agents and workflows |

## Expected result

The skill is published at version 1, and the agent holds it at that version. When you pick the skill in a chat, the
reply records which skill and version ran and the inputs it was given, so a reviewer can see which procedure produced
an answer.

On a team that requires a review, `publishedVersion` stays empty until the publish is approved, so wait for that before you attach the skill. A reviewer approves it, as the `reviewer` profile from
[Connect once](README.md#connect-once).

If you leave out the version, the agent is pinned to the skill's current published version. Pass `version` to pin an older one.

## Next

- [Step-by-step skills](step-by-step-skills.md): Numbered steps with checks, exits and sub-skills.
- [Agent examples](agents.md): The agent these skills attach to.
- [Workflow examples](workflows.md): Fixed steps with a person's approval.
