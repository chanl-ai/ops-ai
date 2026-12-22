# Python SDK

Status: current, checked 2026-12-22 against commit a2e6a36fe. Component definition page, in the
[definition template](template.md); index: [definitions](README.md). Working rules: `sdk/CLAUDE.md` and
`sdk/python/CLAUDE.md`. User guide: [Python SDK](../../sdk/python.md).

## What it is

The `ops-ai` package (import `ops_ai`, version 2.0.0, `sdk/python/pyproject.toml`): `OpsAI` and `AsyncOpsAI` over the
public API, and the `opsai` command line. Developers, the use cases' sdk and cli layers, and the root make targets use it.

## What works today

The unit tests were run at a2e6a36fe: 158 passed in 1.9 s, no stack
(`uv run --isolated --with pytest --with-editable sdk/python pytest -q sdk/python/tests`).

| Behaviour | Proof |
|---|---|
| A client acts only as the credential it is given; no `OPS_*` variable or saved login is read | `tests/test_credentials.py::test_a_client_with_no_credential_refuses_even_when_the_environment_and_a_saved_login_hold_one` |
| `from_login`, `sign_in`, `anonymous` constructors; an anonymous login is refused off this machine | `src/ops_ai/_client.py:555-620`; `tests/test_credentials.py::test_an_anonymous_login_is_refused_for_any_address_that_is_not_local` |
| Every call carries the key and team and returns the unwrapped data | `tests/test_client.py::test_every_call_carries_the_key_and_team_and_returns_the_data` |
| A refusal raises its error class with code and request id; 429 and unknown 409 codes read right | `tests/test_client.py` (`::test_a_refusal_raises_its_class_with_the_code_and_request_id`, `::test_a_429_reads_its_kind_and_retryable_from_the_bodys_code`) |
| Lists walk every page; a repeated cursor stops with an error | `tests/test_paging.py` (three tests) |
| Reads retry; a write without an idempotency key does not | `tests/test_client.py::test_a_read_is_retried_and_a_write_without_a_key_is_not` |
| A person's session renews on 401 and when roles change | `tests/test_client.py::test_a_profile_session_renews_on_401_and_keeps_the_new_tokens`, `::test_a_signed_in_client_renews_once_when_its_roles_changed_and_retries` |
| `runs.wait` stops at a human task; `tasks.decide` finishes the run | `tests/test_client.py::test_wait_returns_at_a_human_task_with_its_id_then_decide_finishes_the_run` |
| The async client behaves the same | `tests/test_client.py::test_the_async_client_unwraps_and_raises_the_same_way` |
| The generated layer matches every service's `openapi.json` | `uv run python sdk/generate.py --check`, run: matches 6 services' documents |
| The wheel installs and imports in an empty folder; the seed example runs on a stack | `make sdk-check` (`sdk/check.sh`; not run here) |
| The upgrading page's snippets run | `tests/test_upgrading.py::test_the_upgrading_page_snippets_run_and_say_what_they_claim` |
| CLI areas (`kb`, `agents`, `people`, `runs` and the rest) | `tests/test_cli_areas.py` (49 tests); `uc-676` passing at the sdk and cli layers |

## Known broken or missing

| Key | Gap |
|---|---|
| K1 | 2.0 refuses `OPS_*` settings outright; the decision of 2026-12-18 is to keep reading them with a deprecation warning before the next release tag, and the credentials test above pins the opposite |
| K2 | Re-uploading a deleted file's bytes reuses the idempotency key and gets 409 for good |
| K3 | Knowledge verbs lack verify, owner, retire and per-call retrieval settings |
| K4 | `opsai` is on PATH only through `uv run` in a checkout |
| K5 | The CLI says no stack answers at :8710 until every port variable is set |
| K6 | Eval on an agent with no cases shows a raw code |
| K7 | Model calls are not reachable through the gateway or an SDK verb |
| K8 | The document card is not in either SDK |
| K9 | Chat retry has no named verb; form-card submit needs a private route |
| K10 | No check that the Python and TypeScript nouns match one for one (`sdk/CLAUDE.md` rule) |

The card for each row, by its key, is in the card map kept with the planning board, not in this repository.

## Must not break

| Contract | Who relies on it | Guard |
|---|---|---|
| The exported names in `src/ops_ai/__init__.py` (`OpsAI`, `AsyncOpsAI`, the error classes, `tool`, `read_frames`) | Outside developers, docs samples | `tests/test_upgrading.py`; `scripts/check-docs.mjs` sample rule; no test pins `__all__`: partly unguarded |
| A client needs an explicit credential (`MissingCredential` otherwise) | Docs samples, use case scripts | `tests/test_credentials.py`; `scripts/check-docs.mjs` refuses a sample that builds a client with no credential |
| Error class per status and code | Callers' `except` clauses | `tests/test_client.py` (three refusal tests) |
| camelCase on the wire from generated models | Every service's request models | `tests/test_client.py::test_a_spec_save_built_from_the_generated_model_keeps_its_base_camel_case_on_the_wire` |
| Generated layer equals the services' documents | Both SDKs, `ops.raw.<service>.<operation>` callers | `sdk/generate.py --check` |
| The package depends only on `httpx` and `typing-extensions` | Outside installs | `make sdk-check` installs the wheel in an empty folder |
| `opsai` verbs and their output | Root make targets (`make/CLAUDE.md`), use cases' cli layer | `tests/test_cli.py`, `tests/test_cli_areas.py`; the cli-layer use cases |
| Hand-written `/v1/chat/*` and model-key calls (`src/ops_ai/_chat.py`, `_models.py`) | Chat use cases, `opsai chat` | `tests/test_chat_routes.py`; outside `generate.py --check`, so a route change there is caught only by this test |

## Owns and does not own

| Job | Owner |
|---|---|
| Client, nouns, waits, streams, paging, retries, errors, the saved login, `opsai` | This package |
| Routes, request and response models, the `x-ops-public` marker | Each service and its `openapi.json` ([API conventions](../api.md)) |
| Generating both SDKs' typed layer | `sdk/generate.py` |
| The same nouns in TypeScript, used by the console | `sdk/typescript` (definition page to do) |
| `opsai plugin validate` and `test` | `packages/ops_plugin_sdk`, through the `plugin` extra |
| Publishing to PyPI | `.github/workflows/sdk-publish.yml` on a `vX.Y.Z` tag |

## Planned

| Key | Change |
|---|---|
| P1 | A new developer connects with a passed or set credential and talks to an agent in a few lines |
| P2 | Deprecation path for `OPS_*` settings and the saved login |
| P3 | Read, extract, add, retrieve and usage verbs with how-to pages that run |
| P4 | Each use case is a docs page whose Python, TypeScript and CLI tabs are the test |
| P5 | People, roles and invites verbs |
| P6 | Demo and use-case scripts call Ops AI through the SDK |

The card for each row, by its key, is in the card map kept with the planning board, not in this repository.

## Last checked

Commit a2e6a36fe on `docs/arch-area-and-component-pages`, 2026-12-22. Ran the unit tests (158 passed) and
`generate.py --check` (6 services match). `make sdk-check` was not run.
