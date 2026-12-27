# Find a customer

Call one read operation with a known email and see the customer record. This folder reuses the sample-team read tool.

```bash
make install && make up DEMO_MODEL=fake && make sample-team
uv run python examples/tools/01-find-a-customer/setup.py
uv run pytest examples/tools/01-find-a-customer/test_example.py
```

Python uses the public SDK and `fixtures/input.json`. From the command line, with the module id that
`setup.py` prints:

```bash
opsai tools run <module id> search_customers --module --real --input query=ada@example.test
```

The full lesson is in [../../../docs/guide/build-with-ops-ai.md](../../../docs/guide/build-with-ops-ai.md).
