# kb-service

Department knowledge bases, their sources (files, typed text, pushed items and plugin sources such as websites), and
passages cited by page and section, on :8740. The designed
surface and what is built are in `docs/services/kb-service/overview.md`.

```
make db-up                    # from the repo root: the compose PostgreSQL
make -C services/kb-service migrate
make -C services/kb-service run
make -C services/kb-service verify
uv run python scripts/seed_demo_knowledge.py   # the banker demo's bases from seed/*.md; --agents sets the bank module up on --tools, then wires the agents
```
