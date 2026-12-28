# Ops AI SDK for Python

Calls the Ops AI platform's public API from Python: agents, workflows, runs, human tasks, cases, tools, knowledge and
files, with an API key acting in one team. Full guide: https://opsai.chanl.ai/docs/sdk/python

```bash
pip install ./sdk/python      # from a clone of the repository
pip install ./ops_ai-*.whl    # from a built file (`uv build --out-dir dist sdk/python` makes it)
```

It needs Python 3.11 or newer and is tested on 3.11 to 3.13. Never install it by its
name until the full guide says so.

```python
from ops_ai import OpsAI

ops = OpsAI(api_key="ok_...", base_url="https://ops.example.com", team="team_claims")
run = ops.runs.start("wf_card_dispute", input={"account": "123"})
run = ops.runs.wait(run["runId"])  # returns when the run ends or stops at a human task
if run.get("taskId"):
    ops.tasks.decide(run["taskId"], "approve")
```

`AsyncOpsAI` has the same surface with every call awaited. Any public operation without a named method is
`ops.raw.<service>.<operationId>(...)`. A client reads nothing from the environment: pass `api_key` and `base_url`, or use
`OpsAI.from_login()` for the person `opsai login` saved in `~/.config/ops-ai/config.json`.

Lists: `ops.agents.list(search="claims")` follows every page (50 rows at a time); a `raw` operation returns one page as
`{"data": [...], "pagination": {...}, "facets": {...}}`. A refused call raises a subclass of `OpsError` with `status`,
`code`, `message` and `request_id`. Both are described in https://opsai.chanl.ai/docs/architecture/api#lists-and-errors.

The `_generated` folder is written by `sdk/generate.py` from the services' OpenAPI documents; run `make sdk` after a
route changes, and `make sdk-check` fails until you do.
