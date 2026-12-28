# Evaluate a known customer

Reuse the A3 look-up agent and score its fixture cases through the public eval route. This folder does not loop `POST /test`.

```bash
make install && make up DEMO_MODEL=fake && make sample-team
uv run python examples/tools/01-find-a-customer/setup.py
uv run python examples/agents/03-look-up-a-customer/setup.py
uv run python examples/agents/11-eval-a-known-customer/setup.py
uv run pytest examples/agents/11-eval-a-known-customer/test_example.py
```

Python uses `ops.agents.eval`. From the command line, run `opsai agents eval <id> --cases fixtures/cases.json`. TypeScript has `ops.agents.eval`, and the console has the agent's Evals tab.

The full lesson is in [../../../docs/guide/agents.md](../../../docs/guide/agents.md).
