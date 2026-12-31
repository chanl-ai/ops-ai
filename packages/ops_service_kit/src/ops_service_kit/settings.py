"""The one place the Runtime reads its environment (spec 17 section 2, rule 4).

Runtime values carry an `OPS_` prefix because a shared secret store may already define `DATABASE_URL` and
others for a different service; an unprefixed name would point the Runtime at that database. Model keys keep
their provider names so the same secrets serve every service.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from functools import cache
from importlib.metadata import entry_points
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit, urlunsplit

from pydantic import AliasChoices, BaseModel, Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SecretsSettingsSource,
    SettingsConfigDict,
)
from pydantic_settings.sources.utils import parse_env_vars

from .flags import Flags
from .flags import check as check_flags
from .tenancy import reserved_problem

_REPO_ROOT = Path(__file__).resolve().parents[4]
# Each service's dev seed lives in its own seed/ folder. A running service reads no tests/ path
# (check_standards rule 3b), so a change to a test fixture cannot change what the product shows.
_SEED_DIR = _REPO_ROOT / "services" / "agents-service" / "seed"
_DEV_SECRETS_KEY = "00" * 32
_DEV_REVIEW_KEY = "dev-review-key-not-secret"
_DEV_SESSION_TOKEN_KEY = "dev-session-token-key-not-secret"
# The console's tool modules, loaded by a dev tools-service so it serves what the console's mock shows.
_TOOLS_SEED = _REPO_ROOT / "services" / "tools-service" / "seed" / "tool_modules.json"
# The development tenant, team and people platform-service seeds in dev.
_PLATFORM_SEED = _REPO_ROOT / "services" / "platform-service" / "seed" / "people.json"


# The entry point group installed plugin packages register under; equals ops_plugin_sdk.loader.GROUP (a tools-service
# test holds the two together, since this package does not import the plugin kit).
PLUGIN_ENTRY_POINTS = "ops_ai.plugins"
# The widest vector an index takes on both supported databases (Azure SQL's vector type; pgvector's HNSW takes 2,000).
MAX_EMBEDDING_WIDTH = 1998
# The keys of an OPS_PRICES entry that code reads, each a price per million tokens.
PRICE_KEYS = frozenset({"input", "output", "cachedInput", "cacheWrite"})
# The width of the vector column on SQL Server; equals ops_store.dialect.MSSQL_VECTOR_WIDTH (ops_store's test holds the
# two together).
MSSQL_EMBEDDING_WIDTH = 1536


@cache
def _installed_plugins() -> bool:
    """Whether any installed package registers a plugin; read once per process, as the installed set only changes
    with a new image."""
    return bool(entry_points(group=PLUGIN_ENTRY_POINTS))


def _secrets_dir() -> Path | None:
    """Secrets as files (Docker and Kubernetes secrets): a file per setting, named after its env name in any case
    (ops_review_key for OPS_REVIEW_KEY), read when no env value is set. /run/secrets unless OPS_SECRETS_DIR names
    another folder; none when the folder does not exist. Read from the environment the settings are being read from,
    each time they are: a service that shares its process reads its own folder, never another's files."""
    folder = Path(environment().get("OPS_SECRETS_DIR") or "/run/secrets")
    return folder if folder.is_dir() else None


class PluginClient(BaseModel):
    """An OAuth client the install registered with a plugin's vendor: its id and its secret."""

    id: str = Field(min_length=1)
    secret: SecretStr


class Endpoint(BaseModel):
    """Another service as this process reaches it: where it is, how long one call may take, and how many more times
    a read that failed in transport is tried."""

    url: HttpUrl
    timeout_s: float = Field(default=10.0, gt=0)
    retries: int = Field(default=2, ge=0)

    @property
    def base(self) -> str:
        """The address as a base URL, with no trailing slash."""
        return str(self.url).rstrip("/")


# How long models-service waits for a provider's whole answer before it refuses the call as provider_timeout.
PROVIDER_WAIT_S = 60.0
# While an answer streams: how often a reply asks whether a person stopped it.
STOP_POLL_SECONDS = 1.0


class ModelsEndpoint(Endpoint):
    """models-service: one call waits for a model's whole answer (an extraction reads a document), so its default
    timeout is a model's, not a quick read's."""

    timeout_s: float = Field(default=120.0, gt=0)


class FilesEndpoint(Endpoint):
    """files-service: an upload or a download carries a file's bytes, and files-service hashes and may scan an upload
    before it answers, so its default timeout is longer than a JSON call's."""

    timeout_s: float = Field(default=30.0, gt=0)


class ConverterEndpoint(Endpoint):
    """The converter worker (deploy/images/converter): drawing a long Word file as a PDF takes seconds, and the worker
    stops its own conversion at 90, so one call waits longer than that."""

    timeout_s: float = Field(default=120.0, gt=0)
    # A file read as text because its drawing failed is drawn again on an ask once its last try is this old, at most
    # this many times (OPS_DOCUMENTS_CONVERTER__REDRAW_AFTER_S, __REDRAW_TRIES).
    redraw_after_s: float = Field(default=86400.0, gt=0)
    redraw_tries: int = Field(default=3, ge=0)


class RunnerWaits(BaseModel):
    """How runner-service's host waits on a guest (OPS_RUNNER_WAITS__*): the epoch tick a run's time limit is counted
    in, the grace after that limit for a guest that trapped but still holds its pipes, and how soon it looks again for
    a guest that has not opened its end of a pipe (open) or has no writer on stdout yet (read)."""

    tick_s: float = Field(default=0.1, gt=0)
    grace_s: float = Field(default=2.0, gt=0)
    open_poll_s: float = Field(default=0.005, gt=0)
    read_poll_s: float = Field(default=0.01, gt=0)


class CardLimits(BaseModel):
    """What kb-service's model reads to write a document's card (OPS_KB_CARD__*): its first `pieces` pieces cut to
    `chars` characters, at most `claims` claims kept, and `max_tokens` of room for a reasoning model's thinking as well
    as the card (at 900 a model that thinks first is cut off and refused)."""

    pieces: int = Field(default=12, ge=1)
    chars: int = Field(default=6000, ge=500)
    claims: int = Field(default=8, ge=1)
    max_tokens: int = Field(default=4000, ge=500)


class PoolSettings(BaseModel):
    """The database connection pool of one process: connections kept, connections opened beyond those under load,
    how long a request waits for one, and how long a statement on SQL Server waits for a lock another save holds."""

    size: int = Field(default=5, ge=1)
    overflow: int = Field(default=10, ge=0)
    wait_s: float = Field(default=30.0, gt=0)
    lock_wait_s: float = Field(default=10.0, ge=0.001)


# The services a process reaches through an Endpoint. Each is set whole as OPS_<NAME>__URL (with __TIMEOUT_S and
# __RETRIES beside it), or by its address alone as OPS_<NAME>_URL.
ENDPOINTS = (
    "agents",
    "tools",
    "kb",
    "files",
    "documents",
    "documents_converter",
    "models",
    "platform",
    "platform_internal",
)


# The service this context runs as and the environment its settings are read from, when several services share one
# process (enter_scope). Unset in a process of one service, which reads its own environment.
_SCOPE: ContextVar[tuple[str, Mapping[str, str]] | None] = ContextVar("ops_service_scope", default=None)


class _Environment(EnvSettingsSource):
    """The environment Settings reads: the scope's when the context is one service of several, else the process's."""

    def _load_env_vars(self) -> Mapping[str, str | None]:
        held = _SCOPE.get()
        if held is None:
            return super()._load_env_vars()
        return parse_env_vars(held[1], self.case_sensitive, self.env_ignore_empty, self.env_parse_none_str)


class ScopedSettings(BaseSettings):
    """Settings read from the environment of the service they are built in: the scope's where several services share
    a process, else the process's. Every settings class a service reads its environment with extends this."""

    # A refused value is never in the error pydantic prints: it can be a key or an address with a password, and a
    # program that builds its settings outside `serve` (a migration, a script) prints that error as it is.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, _Environment(settings_cls), dotenv_settings, file_secret_settings


class Settings(ScopedSettings):
    # An empty value is unset, so a compose file can name every setting and leave the ones a site does not use blank.
    model_config = SettingsConfigDict(
        env_prefix="OPS_",
        env_nested_delimiter="__",
        extra="ignore",
        env_ignore_empty=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The secrets folder is the reading service's own, found now and not when this module was imported.
        files = SecretsSettingsSource(settings_cls, secrets_dir=_secrets_dir())
        return (
            *super().settings_customise_sources(
                settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
            )[:-1],
            files,
        )

    environment: Literal["dev", "test", "production"] = "dev"
    # dev: a fixed user, no sign-in, and only when a development stack or a test names it. platform: every caller is
    # resolved from a platform-service token or API key. An unset value never opens a service.
    auth_mode: Literal["dev", "platform"] = "platform"
    # The database pool (OPS_DB__SIZE, OPS_DB__OVERFLOW, OPS_DB__WAIT_S, OPS_DB__LOCK_WAIT_S).
    db: PoolSettings = PoolSettings()
    # The one deadline of a whole stop of a process that runs several services (MONO=1), counted from the stop signal:
    # requests in flight are dropped `stop_exit_wait_s` before it, a worker still running is cancelled at 0.6 of it, a
    # background loop still in its pass at 0.8 of it, and the services stop at it whatever is left
    # (ops_service_kit.serve). The steps share it, never add up. The process then exits within 4 s more, so this stays
    # 5 s under the smallest grace a platform gives a stopping process (deploy/fly kill_timeout and processes.toml
    # grace_seconds, both 20 s or more). A thread still busy is not cut: the interpreter waits for it, and the process
    # can outlast those 4 s by as long as the thread runs. A service alone in its process has no limit of its own.
    stop_wait_s: float = Field(default=15.0, gt=0)
    # After the stop: how long the tasks still running get to end once cancelled, and then the loop's threads, each.
    # Twice this is the 4 s above. With OPS_TELEMETRY_ENDPOINT set, the spans still queued get what those two steps
    # left of the 4 s, so a collector that does not answer adds nothing to them.
    stop_exit_wait_s: float = Field(default=2.0, gt=0)
    # The base address of an OpenTelemetry collector (OPS_TELEMETRY_ENDPOINT, e.g. https://collector.internal:4318);
    # the process posts its spans to /v1/traces under it (ops_service_kit.telemetry). Unset: no span is recorded and no
    # connection is opened. The address carries no credentials, query, fragment, space or control character, and no
    # log line prints it.
    telemetry_endpoint: str | None = None
    # How long each step of a post to that collector may take: connecting, sending, waiting for the answer. A post is
    # tried once, so a longer wait holds a batch in memory for longer during an outage and never sends it again.
    telemetry_post_timeout_s: float = Field(default=5.0, gt=0)
    # How long a starting process waits for a service it needs at start (kb-service's seed uploads through
    # files-service), and how long each probe of it may take: a short probe keeps the whole wait near ready_wait_s.
    ready_wait_s: float = Field(default=60.0, gt=0)
    ready_probe_s: float = Field(default=2.0, gt=0)
    # Each service this process calls. None: this install does not run that service, or this process does not call it.
    # A service names the ones it cannot run without as `Service.endpoints`, which the shared start requires first.
    agents: Endpoint | None = None
    tools: Endpoint | None = None
    kb: Endpoint | None = None
    files: FilesEndpoint | None = None
    documents: Endpoint | None = None
    # The converter worker documents-service draws Word files and decks with (OPS_DOCUMENTS_CONVERTER_URL).
    documents_converter: ConverterEndpoint | None = None
    # models-service (OPS_MODELS_URL), and platform-service's public port (OPS_PLATFORM_URL: floors, policies).
    models: ModelsEndpoint | None = None
    platform: Endpoint | None = None
    # platform-service's internal port, which introspects API keys, mints acting-for tokens and keeps the audit log.
    platform_internal: Endpoint | None = None
    page_size_default: int = Field(default=20, ge=1)
    page_size_max: int = Field(default=50, ge=1)
    database_url: str = "postgresql+asyncpg://ops:ops@localhost:5477/ops_runtime"
    # How long one attempt to open a database connection may take, and how many attempts are made before the connect
    # fails (ops_store.database). On a loaded host the first attempt has stalled for a minute with no reply.
    database_connect_timeout_s: float = 30.0
    database_connect_attempts: int = 3
    # How long /health's database probe (ops_store.database.reachable) waits, connect included, before it answers
    # unreachable; a health check is polled every few seconds and must not wait out the connect attempts above.
    database_health_timeout_s: float = Field(default=2.0, gt=0)
    # The address every service's HTTP server listens on. A container sets 0.0.0.0 so other containers reach it; on a
    # host the default keeps each port local to the machine. `*` listens on every address, IPv4 and IPv6: a Fly
    # machine needs both (health checks arrive over IPv4, the private network is IPv6), and `::` alone is IPv6 only
    # because asyncio sets IPV6_V6ONLY on the sockets it opens.
    bind_host: str = "127.0.0.1"
    port: int = 8700
    # The runtime's alias, which models-service serves; no vendor model is named here (a direct call sets one).
    model_alias: str = "default"
    # The alias a chat reply reruns on when the person taps Think harder (OPS_THINK_HARDER_ALIAS); empty offers no chip.
    think_harder_alias: str = "thinking"
    # With the flag tool_search on, an agent with more granted tools than this searches for its tools instead
    # of being sent every schema; 0 means always, None the agent kernel's default (TOOL_SEARCH_ABOVE, 30). The most is
    # 120: the same number caps the pinned tools sent on every step, and a request to the model provider holds at most
    # 128 tools, with the kernel's own built-in tools beside them.
    tool_search_above: int | None = Field(default=None, ge=0, le=120)
    # With the same flag, fewer tools whose schemas pass this many estimated tokens are searched for too; None the
    # kernel's default (TOOL_SEARCH_TOKENS, 12000).
    tool_search_tokens: int | None = Field(default=None, ge=0)
    # Calls to present, search_tools and load_skill in one turn for an agent that sets none; None the kernel's
    # default (MAX_BUILTIN_CALLS, 6).
    max_builtin_calls: int | None = Field(default=None, ge=0)
    # The most tokens a document read may ask the model to write (OPS_EXTRACT_OUTPUT_TOKENS), sent on every read.
    # 8,000 is about 50 line items of five fields; the sample reads need under 1,500. Writing 8,000 inside
    # models-service's wait for a provider (PROVIDER_WAIT_S, 60 seconds) needs about 133 tokens a second, so on a
    # slower model a long read ends as model_late, not reply_cut_off; lower this for such a model.
    extract_output_tokens: int = Field(default=8000, ge=256)
    # The most tokens the ask after a cut-off reply may write (OPS_EXTRACT_RETRY_OUTPUT_TOKENS); the ask is made with
    # at least one more than the first so a retry always has more room. The model's own ceiling still applies.
    extract_retry_output_tokens: int = Field(default=16000, ge=256)
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY"))
    openai_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("OPENAI_API_KEY"))
    # Read here only so the agents kernel's direct path can refuse an Azure key; models-service reads and checks
    # the install's model connection itself (ops_models.connection_settings), so no other service fails on it.
    openai_api_type: str | None = Field(default=None, validation_alias=AliasChoices("OPENAI_API_TYPE"))
    cors_origins: list[str] = ["http://localhost:3016", "http://localhost:3017"]
    # agents-service's catalogue and start-up seeds. Outside dev it is unset unless named, so production starts empty;
    # tests name tests/fixtures/seed.
    seed_dir: Path | None = _SEED_DIR
    # The chat agents to seed, when not seed_dir's chat_agents.json.
    agents_seed_file: Path | None = None
    # Dev only: channel deployments to seed at start (a graph on a channel), e.g. services/agents-service/seed/
    # deployments.json. Rows that exist are updated to the file.
    deployments_seed_file: Path | None = None
    # Mail in is a team's own mailbox records (Channels > Email), each read by its provider; a dev stack's are on
    # GreenMail. No setting names a mailbox.
    # The IMAP server a mailbox of provider gmail signs in to.
    gmail_imap_host: str = "imap.gmail.com"
    # The SMTP server a Gmail mailbox's replies go through when its sender names none.
    gmail_smtp_host: str = "smtp.gmail.com"
    graph_url: str = "https://graph.microsoft.com"
    graph_login_url: str = "https://login.microsoftonline.com"
    # The install's own Microsoft 365 app, for mail_provider "graph" only: the platform's sender, not a team's mailbox.
    graph_tenant_id: str | None = None
    graph_client_id: str | None = None
    graph_client_secret: SecretStr | None = None
    # Dev only: the team mailboxes to connect at start (Channels > Email records), e.g. services/agents-service/seed/
    # mailboxes.json. Rows that exist are replaced by the file's.
    mailboxes_seed_file: Path | None = None
    # How often the workflow worker reads each bound mailbox.
    email_poll_seconds: float = 30.0
    # The shortest gap between two runs a saved schedule may ask for, every rule kind alike. Only a save checks it (a
    # save applies at once, outside versions), so raising it leaves saved schedules running and refuses each at its
    # next save (docs/architecture/roles-and-permissions.md).
    schedule_floor_minutes: int = 5
    # Mail out (packages/ops_email): "none" fails every send with that reason; "smtp", "resend" and "graph" send from
    # `mail_from`; "fake" is dev only and writes each message to `mail_fake_out_dir`.
    mail_provider: Literal["none", "fake", "smtp", "resend", "graph"] = "none"
    mail_from: str | None = None
    mail_fake_out_dir: Path = _REPO_ROOT / ".run" / "fake-mail-out"
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    # The install's own SMTP account: system-wide. A team sends from its own mailbox records, each with its secret.
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = True
    # How long one IDLE on an IMAP mailbox waits before the listener asks again.
    email_idle_seconds: float = 25.0
    resend_url: str = "https://api.resend.com"
    resend_api_key: SecretStr | None = None
    turn_deadline_seconds: float = 120.0
    # While an answer streams, a reply asks at most this often whether a person stopped it (agents-service
    # api/turn_stop.py): one read of the thread's row each time, which nobody waits for. A read that fails counts as not
    # stopped, and the next one asks again.
    stop_poll_seconds: float = Field(default=STOP_POLL_SECONDS, gt=0)
    # How long agents-service waits for platform-service to say whether a person may still use an agent
    # (api/waiting_words.py). No answer in that time counts as not known, never as a yes or a no.
    right_check_wait_seconds: float = Field(default=1.5, gt=0)
    # A run holds its thread's lease and renews it every third of the TTL; a lease past expiry belongs to a dead
    # process, and the sweeper (every sweep_interval) continues that thread from its last checkpoint.
    lease_ttl_seconds: float = 15.0
    sweep_interval_seconds: float = 3.0
    # The SLA timer poller's interval (E5). 0 turns it off, as tests do to drive it one poll at a time.
    timer_poll_seconds: float = 1.0
    # The workflow runner's worker (`python -m ops_agents.api.worker`): how often an idle worker polls engine_work, and
    # how many runs one worker process runs at once.
    engine_poll_seconds: float = 0.5
    engine_concurrency: int = 4
    # How many work rows of one team (or one concurrency key a workflow names) may run at once across every worker; a
    # team at its cap waits while other teams' rows are claimed. Runs waiting for a person or a timer do not count.
    # None: no cap.
    engine_team_cap: int | None = Field(default=None, gt=0)
    # How often the worker's run reconciler looks for runs nothing is working on and marks them Stuck.
    engine_reconcile_seconds: float = Field(default=60.0, gt=0)
    # A Server-Timing header on every response; off by default because it tells a caller how long internal work took.
    # The request's log line (http.request) is written either way.
    request_timing: bool = False
    # Feature flags turned on for this install, from the install config: OPS_FLAGS=mcp_gateway,tool_search (a
    # JSON list also reads). Every flag is off unless named; a name not in ops_service_kit.flags.FLAGS stops the service
    # at start.
    flags: Annotated[list[str], NoDecode] = Field(default_factory=list[str])
    # The install's one plugins folder: each plugin is a folder in it, put there by `opsai plugin
    # install`. The repo's plugins/ locally; a mounted volume in Docker and Kubernetes (OPS_PLUGINS_DIR). tools-service
    # loads every plugin in it at start, and kb-service reads knowledge through them, whenever it holds any.
    plugins_dir: Path = _REPO_ROOT / "plugins"
    # The plugins Ops AI ships built in (builtin-plugins/ in the checkout; the image sets OPS_BUILTIN_PLUGINS_DIR), so a
    # fresh clone or image has every app and template pack with no fetch step. A folder of the same name in plugins_dir
    # replaces the built-in one: loading both would refuse the plugin in both places.
    builtin_plugins_dir: Path = _REPO_ROOT / "builtin-plugins"
    # Plugin package folders tools-service loads beside the plugins folder, for a developer trying a plugin on a
    # local stack before it is packaged: OPS_PLUGIN_PATHS='["/path/to/src/ops_plugin_x"]'. Empty everywhere else.
    plugin_paths: list[str] = Field(default_factory=list[str])
    # The install's own OAuth client for each plugin, registered once with the vendor and used by every team that does
    # not bring its own: OPS_PLUGIN_CLIENTS='{"opsai.salesforce": {"id": "...", "secret": "..."}}', set from the
    # deploy's secret store. A client id and secret an account admin saves in the console take its place.
    plugin_clients: dict[str, PluginClient] = Field(default_factory=dict[str, PluginClient])
    # Settings fixed for every team of a plugin, which no team can change: OPS_PLUGIN_LOCKED='{"opsai.salesforce":
    # {"api_version": "61.0"}}'. An installed plugin is offered to every team; each team turns it on for itself.
    plugin_locked: dict[str, dict[str, str | int | float | bool]] = Field(
        default_factory=dict[str, dict[str, str | int | float | bool]]
    )
    # The most text one call to agents-service's AI step route reads (tick 31): the kernel caps a step at two
    # model calls, so this bounds what one outside call can spend.
    ai_step_max_text_chars: int = Field(default=50_000, ge=1)
    # AI step route calls a team may make in a minute: the model key's budget is the service's, not the team's.
    ai_step_calls_per_minute: int = Field(default=60, ge=1)
    # The chat builder's drafter (POST /v1/agents/spec/draft and /spec/try): the alias it runs on, with no fallback to
    # model_alias, so a deployment that names none fails at boot rather than drafting on the chat model.
    agents_builder_alias: str = Field(default="builder", min_length=1)
    # Drafts one person may ask for in an hour, counted from the draft budgets at the model gateway; 200 is the most
    # its budget query reads at once.
    agents_drafts_per_hour: int = Field(default=30, ge=1, le=200)
    # What one draft or try may spend, held at the model gateway as a `draft` budget.
    agents_builder_budget_usd: float = Field(default=0.25, gt=0)
    # Model requests in one draft.
    agents_builder_max_steps: int = Field(default=8, ge=1, le=20)
    # Fault injection for the use case that proves crash recovery (uc-081), never set on a real deployment: the worker
    # kills itself with SIGKILL right after this node's step row is recorded, and with the second the wrapper ignores
    # recorded steps, which is the failure the use case must catch.
    engine_fault_kill_after_node: str | None = None
    engine_fault_ignore_recorded: bool = False
    # Fault injection for uc-567, never set on a real deployment: the mail listener fails to start the run of a message
    # whose subject contains this, as a message that breaks a start would, so the use case sees it set aside.
    email_fault_fail_subject: str | None = None
    # The tool gateway (E3). Unset keeps write tools in this process; set, every write tool and send_reply go to the
    # gateway, which runs them only when OPA accepts the call's approval token.
    gateway_url: str | None = None
    # tools-service, for agents-service to apply a tool module review decided in Reviews. Unset, the gateway's
    # address is used; with neither, a decision waits to be applied.
    tools_url: str | None = None
    # Model prices per million tokens by alias (E12), e.g. OPS_PRICES='{"default": {"input": "1.25", "output": "10"}}'.
    # An alias with no entry costs zero, which is right for a scripted or self-hosted model. An entry may also give
    # "cachedInput" and "cacheWrite", which models-service writes on the install's shared aliases.
    prices: dict[str, dict[str, str]] = Field(default_factory=dict[str, dict[str, str]])
    gateway_port: int = 8720
    # Dev only: the tool-module registry is seeded from this file when it starts on an empty tenant.
    tools_seed_file: Path = _TOOLS_SEED
    # tools-service encrypts tool secrets with this AES-256 key, 64 hex characters, from your secrets manager. The
    # default is public and works in dev only.
    secrets_key: SecretStr = SecretStr(_DEV_SECRETS_KEY)
    # Where secret values are kept (ops_service_kit.credentials): `sealed` seals each into its row under secrets_key;
    # `memory` keeps them in the process, for running a suite on a vault-shaped adapter, refused outside dev and test.
    credential_store: Literal["sealed", "memory"] = "sealed"
    # A CA bundle tools-service trusts for its outbound https, for systems whose certificates an internal CA issued.
    egress_ca_file: Path | None = None
    # The id a new workspace's Security team is given: the first workspace's (`python -m ops_platform.bootstrap`) and
    # the dev seed's (seed/people.json). A running service reads each workspace's own record, never this.
    security_team_id: str = "team_security"
    # Dev only: host names tools-service resolves to these addresses instead of asking DNS, so a use case can reach a
    # local fake as if it were a bank system. Refused outside dev.
    egress_resolve: dict[str, str] = Field(default_factory=dict[str, str])
    # models-service: model egress, aliases, keys and budgets. Unset, agents-service admits every key (E12's AdmitAll);
    # set, it asks models-service before opening a thread.
    models_url: str | None = None
    # kb-service's base URL. Set, agents search its knowledge bases and check thread grants against them; unset, the
    # fixture catalogue's knowledge stands in (unit tests).
    kb_url: str | None = None
    # agents-service's base URL for other services (tools-service reads its workflows); unset, the local agents port.
    agents_url: str | None = None
    models_port: int = 8730
    kb_port: int = 8740
    # Where kb-service keeps uploaded files and their records (the files-service library on a local object store).
    kb_files_dir: Path = _REPO_ROOT / ".data" / "kb-files"
    # files-service: its port, its base URL for other services (unset, the local port), and where the local backend
    # keeps objects. Scanning "off" marks files clean at completion; files-service refuses it outside dev (files 5.3.1),
    # and the stack sets it for dev. The default passes everywhere, so no other service's Settings depends on it;
    # "eicar" scans inline with the EICAR test engine; "hook" leaves files pending until a scanner posts a result.
    files_port: int = 8750
    files_url: str | None = None
    # documents-service: what is read from a file, beside files-service, which keeps the bytes.
    documents_port: int = 8760
    documents_url: str | None = None
    # The converter worker that draws Word files and decks as PDF (deploy/images/converter); unset reads them as text.
    documents_converter_url: str | None = None
    # How long pandoc may take on one Word, HTML or other text file, and Tesseract's orientation check on one page
    # picture, before documents-service gives up on that file or page.
    documents_pandoc_timeout_s: float = Field(default=60.0, gt=0)
    documents_upright_timeout_s: float = Field(default=20.0, gt=0)
    # The OCR mode files are read with for a knowledge source and for a chat attachment or read_file: "auto" reads
    # scanned pages and the picture parts of mixed pages, "off" reads text layers only, "always" OCRs every page.
    # A server without Tesseract reports OCR as missing in documents-service's /health and fails each scanned page.
    kb_ocr: Literal["off", "auto", "always"] = "auto"
    # Whether a file source splits a lookup table into one piece per row by default (the `documents` steps). False is
    # the old split, which every install starts on until row pieces are shown to answer no worse: new and settings-less
    # sources split as they did before rows became pieces, and it is the way back if they answer worse. Only
    # kb-service reads it, to choose the defaults it gives a source. It is false in the code and in the deploy files,
    # for the whole install (there is no per-team switch); rows are turned on per source after the table eval, and
    # `true` here turns them on as the default for every source.
    kb_table_rows_default: bool = False
    # Whether PostgreSQL fills kb_unit_words, the word table SQL Server's keyword search reads and always has.
    # PostgreSQL searches with its own full-text index, so there the table is written for a measurement of the two
    # and nothing reads it.
    kb_word_table: bool = False
    # The most documents one bulk action on a knowledge base takes (POST /v1/items/bulk).
    kb_bulk_max: int = Field(default=200, ge=1, le=1000)
    # The most knowledge bases one search call spans.
    kb_bases_per_call: int = Field(default=10, ge=1, le=50)
    attachments_ocr: Literal["off", "auto", "always"] = "auto"
    # runner-service: runs code tools' functions in Python on WASM, with no network and no secrets.
    # tools-service calls it at runner_url; unset, a code operation fails runner_unavailable. The CPython WASI build is
    # fetched by `make -C services/runner-service wasm` from runner_wasm_url into runner_cache_dir, and the runner
    # refuses to start unless its SHA-256 is runner_wasm_sha256. Concurrency bounds host memory: the base plus N times
    # a run's memory cap.
    runner_port: int = 8770
    runner_url: str | None = None
    runner_wasm_url: str = (
        "https://github.com/vmware-labs/webassembly-language-runtimes/releases/download/"
        "python%2F3.12.0%2B20231211-040d5a6/python-3.12.0.wasm"
    )
    runner_wasm_sha256: str = "e5dc5a398b07b54ea8fdb503bf68fb583d533f10ec3f930963e02b9505f7a763"
    runner_cache_dir: Path = _REPO_ROOT / ".data" / "runner"
    # wasmtime's compiled-module cache; unset, runner_cache_dir/compiled. Kubernetes points it under /tmp, since its
    # read-only root filesystem leaves the build's folder unwritable.
    runner_compiled_dir: Path | None = None
    runner_concurrency: int = 2
    # The most a code operation may ask for; its own limits default to 256 MB, 10 s and 20 calls.
    runner_max_memory_mb: int = 1024
    runner_max_time_s: float = 60.0
    runner_max_calls: int = 100
    # How long the one download of the WASI build may take (`make -C services/runner-service wasm`): about 25 MB.
    runner_fetch_timeout_s: float = Field(default=120.0, gt=0)
    runner_waits: RunnerWaits = RunnerWaits()
    # files-service's public base, path included (e.g. https://ops.example/api/files), when a proxy serves it under a
    # path it strips: every upload and download URL the service hands out is built on it. Unset, the request's base.
    files_public_url: str | None = None
    # tools-service's public base, path included (e.g. https://ops.example/api/tools). A team's MCP address is
    # `<tools_public_url>/mcp/<team>`: an assistant's token is issued for that address only, so platform-service (which
    # checks the resource it is asked for) and tools-service (which checks the token's audience) both read it. Unset,
    # only API keys open an MCP address.
    tools_public_url: str | None = None
    files_dir: Path = _REPO_ROOT / ".data" / "files"
    files_scanning: Literal["off", "eicar", "hook"] = "hook"
    # This process's own key at models-service: agents-service's turns, files-service's extractions. With
    # models_url, every model call runs through models-service on its alias, and no process needs a provider key
    # (ADR-0008). Unset, agents-service's turns use the direct provider and files-service cannot extract.
    models_key: SecretStr | None = None
    # The environment's one embedding model: a models-service alias of kind embedding and the width its vectors are
    # asked at. Every knowledge piece is embedded with it; changing either embeds every piece again and reads nothing
    # again. Widths above 1,998 are refused here, at start-up, because the vector index caps them (pgvector's HNSW
    # index at 2,000, Azure SQL's vector type at 1,998).
    embedding_alias: str = "bank-embed"
    # What kb-service's key may spend on likely questions, FAQ drafts and embeddings in one UTC day, across every
    # tenant (models-service refuses past it); each source's own ceiling per run is a source setting ($5 by default).
    kb_ai_daily_cap: float = 50.0
    # The chat-model alias kb-service reranks and rewrites questions on, for a knowledge base that names none of its
    # own (its retrieval's queryModel). Both steps are off on a base until its owner turns them on.
    kb_query_alias: str = "bank-standard"
    # How long kb-service waits for agents-service's "used by" on a knowledge base list or page, asked once: the page
    # answers without it (usage unknown) rather than hold the console for the agents endpoint's tries and timeout.
    kb_used_by_timeout_s: float = Field(default=5.0, gt=0)
    # How long tools-service waits for files-service on one letter call. A section's write reads the document first,
    # with no retry, and is sent once more when its reply was lost, so three of these fit the tool's own 20 s limit.
    tools_letter_timeout_s: float = Field(default=6.0, gt=0)
    # How long kb-service waits, once and with no retry, for platform-service to name the owners a knowledge page shows:
    # past it the page shows the stored owners rather than wait on the directory.
    kb_people_timeout_s: float = Field(default=2.0, gt=0)
    # The time one knowledge search's model steps share (rewrite, the question's embedding, rerank, in sequence); a
    # step past it is skipped and the answer says so. Below the shortest wait of a caller of the search (tools-service
    # 5 s, agents-service 10 s), so a slow model never fails the caller's request. Ingest-time embedding is not bound.
    kb_search_wait_s: float = Field(default=4.0, gt=0)
    # How long Sync now, Refresh, Retry failed and Add documents wait for their sync before answering it `queued`.
    # Below the SDK and CLI request timeout (30 s).
    kb_sync_wait_s: float = Field(default=25.0, ge=0)
    # How many MB one sync of a source brings in, by the sizes the system lists; the next sync brings in the rest.
    kb_sync_run_mb: int = Field(default=2048, ge=1)
    # The time the query route waits for a chat model to write an answer from the passages; past it the passages come
    # back with the reason. Longer than the search wait because writing takes seconds; only the console's query route
    # (the Playground) waits this long, never the search route that tools-service and agents-service call.
    kb_answer_wait_s: float = Field(default=15.0, gt=0)
    # The time the reranker has to score the fused pieces; past it the fused order stands and the answer says so.
    kb_rerank_wait_s: float = Field(default=6.0, gt=0)
    # Rerank scores less than this below the best are one fit, ordered by their fused score (ops_kb.service).
    kb_rerank_tie: float = Field(default=0.5, ge=0)
    # How many days a cached rerank score is kept before the knowledge schedule deletes it.
    kb_scores_kept_days: int = Field(default=30, ge=1)
    kb_card: CardLimits = CardLimits()
    # How many days a file downloaded from a written document is kept, in Files and in its list of downloads.
    written_export_keep_days: int = Field(default=30, ge=1)
    # The most drawing one such file may take; past it the download ends as too large.
    written_export_draw_seconds: float = Field(default=60.0, gt=0)
    # And the most memory, in megabytes. The drawing shares one machine with the service.
    written_export_draw_memory_mb: int = Field(default=256, ge=64)
    embedding_width: int = 1536
    # The share of saved eval cases a version must pass before a publish check passes (0-1); the check blocks the
    # publish at the risk tiers whose steps are blocking (agents-service domain.evals).
    eval_min_pass_rate: float = 0.8
    # Dev only: provider credentials by the name a provider connection's `keyRef` gives, as JSON in
    # OPS_MODEL_PROVIDER_KEYS, behind the keys an account admin saves on Settings > Model providers. Outside dev a key
    # here stops models-service's start-up.
    model_provider_keys: dict[str, SecretStr] = Field(default_factory=dict[str, SecretStr])
    # models-service dev seed: with this set (the fake OpenAI's /v1 URL, services/models-service/scripts/fake_openai),
    # it seeds connection openai-local at that URL and binds alias default to it. The row is the switch afterwards:
    # PUT the connection's baseUrl to https://api.openai.com/v1 to make the same alias real.
    models_fake_openai_url: str | None = None
    # models-service: a folder of extra provider type entries (one JSON file each) loaded after the built-in registry,
    # so an install or a test adds a provider type with no code change. An entry that fails validation stops start-up.
    models_provider_registry_extra: Path | None = None
    # How long a rotated model key's previous secret keeps working, so callers can pick up the new one.
    model_key_overlap_seconds: int = 900
    # models-service budgets and the replay record (docs/design/agents-v2/model-gateway.md, "Settings").
    # Hours a recorded answer can be replayed; a retry after that pays for the call again.
    models_replay_hours: int = Field(default=168, ge=1)
    # Request fields left out of the replay hash besides stream, user, metadata and stream_options.
    models_replay_strip_fields: list[str] = Field(default_factory=list[str])
    # Life of a reservation whose call never settled.
    models_reservation_seconds: int = Field(default=300, ge=1)
    # The most one model call may take before its answer starts, its retries and their waits included; below
    # models_reservation_seconds, so the reservation outlives the call. A provider's Retry-After longer than the time
    # left ends the call with the provider's refusal.
    models_call_deadline_s: float = Field(default=240, gt=0)
    # Output tokens a reservation assumes when the request sets no max_tokens.
    models_reserve_output_tokens: int = Field(default=1024, ge=1)
    # Calls of purpose check or judge admitted past a spent budget, per replay key.
    models_check_calls_per_key: int = Field(default=6, ge=0)
    # max_tokens forced on a call of purpose closing.
    models_closing_max_tokens: int = Field(default=600, ge=1)
    # Refuse a model key of kind agent, workflow or purpose that sends no X-Budget-Id (422 budget_required). Off
    # until every caller sends the budget headers.
    models_require_budget: bool = False
    # How many times LiteLLM sends again an openai-compatible call the provider failed as passing (a 429, a 5xx, a
    # timeout, a dropped connection).
    models_litellm_retries: int = Field(default=2, ge=0, le=5)
    # How long one LiteLLM attempt waits on the provider (to connect, and between the parts of its answer) before it is
    # refused as provider_timeout; a stream that keeps sending runs past it.
    models_provider_wait_s: float = Field(default=PROVIDER_WAIT_S, gt=0)
    # How long one attempt waits for a provider to accept the connection, on every adapter, before it is refused as
    # provider_unreachable. Short, so a host that never answers is told from one that is slow: a connected provider
    # keeps models_provider_wait_s to answer.
    models_provider_connect_s: float = Field(default=5.0, gt=0)
    # Fewest seconds a caller must have left after the backoff for models-service to retry a failed attempt; that
    # retry's connect is cut to the time left. Below it the attempt's own failure is returned, since a connect much
    # shorter than this can time out on a healthy provider and name it unreachable.
    models_retry_floor_s: float = Field(default=1.0, gt=0)
    # Seconds a caller keeps back from the time it has left when it tells models-service (X-Call-Deadline-S), so the
    # answer reaches it before its own wait ends.
    models_deadline_margin_s: float = Field(default=0.5, ge=0)
    # platform-service: the identity issuer. The public port serves sign-in and the key set; the internal port serves
    # API-key introspection and is never exposed by the public host.
    platform_url: str | None = None
    platform_port: int = 8710
    platform_internal_port: int = 8711
    # How long a closed workspace can be restored by its owner before its records are purged, and how long a team stays
    # archived before it can be deleted. The use-case stack sets both to 0.
    workspace_restore_days: int = 30
    team_delete_after_days: int = 30
    # Where other services reach the internal port to introspect API keys. Unset: this machine's internal port, as when
    # every service runs on one host; each in its own container names platform-service's address on a private network.
    platform_internal_url: str | None = None
    # base64url of the 32-byte Ed25519 private key; required outside dev, where an unset key refuses to start.
    platform_signing_key: SecretStr | None = None
    platform_signing_kid: str = "platform-1"
    # Every service a platform token may be presented to; each verifies its own name is in the token's `aud`.
    platform_audiences: list[str] = ["platform", "agents", "tools", "models", "hitl", "kb", "files", "documents"]
    # Dev only: the one password for every seeded person. Ignored outside dev, where password sign-in is closed.
    platform_demo_password: SecretStr = SecretStr("northfield-demo")
    platform_seed_file: Path = _PLATFORM_SEED
    # Where the Risk area's reads come from (flag risk_area): "sample" serves the fictional portfolio in
    # risk_sample_file to every team and refuses writes; "stored" serves each team's saved projects
    # (ops_platform.risk.source_for) and needs the kb and agents endpoints. Saved projects are the default; the sample
    # stays for a demo install, set by OPS_RISK_SOURCE=sample.
    risk_source: Literal["sample", "stored"] = "stored"
    # How many AI Risk questions one person may ask in an hour, counted from their `risk.ask` audit entries; past it
    # an Ask is refused 429 `ask_limit` before Knowledge is asked, so one person cannot run up the model's cost.
    risk_asks_per_hour: int = Field(default=60, ge=1)
    # How long a risk project's hub waits, once, for agents-service to name the project's agent or workflow; past it
    # the hub opens with the name unknown.
    risk_subject_read_timeout_s: float = Field(default=1.0, gt=0)
    # How long an Ask in AI Risk waits for kb-service's one answer over a project's base and the team corpus: a search
    # and a rerank of each base, then the model's answer, which kb-service bounds at kb_search_wait_s + kb_rerank_wait_s
    # + kb_answer_wait_s (4 + 6 + 15 s) with some room for the second base. Past it the Ask fails with 503.
    risk_answer_timeout_s: float = Field(default=35.0, gt=0)
    risk_sample_file: Path = _REPO_ROOT / "services" / "platform-service" / "seed" / "risk-sample.json"
    # The services whose background jobs platform-service joins into one list (GET /v1/jobs), by endpoint name, in the
    # order shown: those that answer /v1/jobs today. Each needs its address (OPS_AGENTS_URL, OPS_KB_URL,
    # OPS_DOCUMENTS_URL), or platform-service refuses to start.
    jobs_owners: list[str] = ["agents", "kb", "documents"]
    # How long each of them has to answer a jobs call; past it a list leaves it out and names it, and one job answers
    # 503. They are asked at the same time, so this is also the longest the list waits.
    jobs_owner_timeout_s: float = Field(default=2.0, gt=0)
    # Dev only: the sample teams' manifests (`make sample-teams` installs them). Their people who have an account are
    # offered on the dev sign-in page beside the seed's; a missing folder offers none.
    platform_sample_teams_dir: Path = _REPO_ROOT / "scripts" / "sample-team" / "teams"
    # Dev seed only: on, every seeded person also holds Admin in every team, so a person trying the console is never
    # held back by a role. Off by default: the seed's own roles stand, so a viewer is a viewer and a role test
    # means something. Never read by migrations, the bootstrap or any product default.
    seed_everyone_admin: bool = False
    # Sign-in. platform-service's public origin, which identity providers send people back to (the OIDC
    # redirect URI and the SAML consumer URL are built on it), and the console's origin, where a finished SSO sign-in
    # and a reset link land. Unset, SSO and reset refuse with `sso_not_configured`.
    platform_public_url: str | None = None
    console_url: str | None = None
    # The DNS servers that prove a workspace's email domain by its TXT record, as `host:port`; empty asks the
    # system's resolvers. A bank that resolves through its own servers names them here.
    signin_dns_servers: list[str] = Field(default_factory=list[str])
    signin_dns_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    # Identity-provider metadata and OIDC discovery are fetched over https from public addresses only
    # (ops_service_kit.public_address). A bank whose provider sits on its own network lists that network here, in CIDR.
    signin_fetch_ranges: list[str] = Field(default_factory=list[str])
    # Dev only: those fetches reach the local fake identity provider over plain http on loopback, unchecked.
    signin_fetch_local: bool = False
    # How long one call to an identity provider may take: OIDC discovery and token exchange, SAML metadata.
    signin_http_timeout_seconds: float = Field(default=15.0, gt=0, le=60)
    # Wrong passwords (sign-in and step-up together) a person may type in a window before both refuse them for the
    # lockout time, and reset links one person may be sent per window. A used reset link ends a lock.
    # The service provider's own key pair for SAML, PEM: it signs requests to identity providers that ask for
    # it, decrypts assertions encrypted to the certificate, and the certificate is published in the SP metadata. Unset,
    # a provider cannot be set to sign requests or require encryption.
    saml_sp_key: SecretStr | None = None
    saml_sp_certificate: str | None = None
    signin_max_failures: int = Field(default=5, ge=1)
    signin_failure_window_seconds: int = Field(default=900, ge=1)
    signin_lockout_seconds: int = Field(default=900, ge=1)
    # Wrong passwords one source address may send in the same window, whichever emails they name, before sign-in
    # from it is refused for the lockout time. Above the per-person limit, since an office behind one address
    # shares it; a right password never clears it, or one account of the guesser's own would reset it. 0 turns the
    # per-address count off, for an install whose proxy cannot pass the caller's address on (see
    # forms_trusted_proxies): there every caller has the proxy's address, and one count would lock them all.
    signin_address_max_failures: int = Field(default=50, ge=0)
    password_reset_max_per_window: int = Field(default=3, ge=1)
    password_reset_window_seconds: int = Field(default=3600, ge=1)
    # PBKDF2-SHA256 work factor for stored passwords; a hash made with fewer is replaced at the next sign-in.
    password_hash_iterations: int = Field(default=600_000, ge=1)
    password_min_length: int = Field(default=12, ge=8)
    # How long a round trip to an identity provider may take, and how long a reset link works.
    signin_flow_seconds: int = Field(default=600, ge=30)
    password_reset_seconds: int = Field(default=3600, ge=60)
    # platform-service's first tenant, its Security team (named by security_team_id) and one admin, written once by
    # `python -m ops_platform.bootstrap` where nothing seeds, as on a staging or production install. Unset outside that
    # step; the password is the admin's first one, changed after sign-in.
    bootstrap_tenant_id: str | None = None
    bootstrap_tenant_name: str | None = None
    # One tenant per install (`single`, the default: a bank runs its own deployment, its tenant bootstrap_tenant_id or
    # the dev seed's `local`) or many on one deployment (`multi`, created by the provisioner). Every code path
    # and isolation rule is the same in both; single only refuses creating any other tenant, 409 single_tenant.
    tenancy_mode: Literal["single", "multi"] = "single"
    # Strangers may make their own accounts (the hosted install). Off on a company's own install, with one account or
    # many; refused in single mode and with no mail provider. While off, every account may call the install's shared
    # default model (`shared_default_on`); while on, each account brings its own.
    public_signup: bool = False
    bootstrap_team_name: str | None = None
    bootstrap_admin_email: str | None = None
    bootstrap_admin_name: str | None = None
    bootstrap_admin_password: SecretStr | None = None
    # How long a platform token lives; a session renews it with its refresh token. Use cases shorten it to watch one
    # expire.
    platform_token_ttl_seconds: int = Field(default=900, ge=1, le=3600)
    # How long after a console refresh token rotates the previous one is still accepted: a renewal's reply can be lost
    # to a page that unloads before it is stored, and the next page then presents the spent token. Past the window a
    # rotated token is a copy and ends the session. 0 accepts no previous token. A minute is the most: a copied token
    # works for as long as the window lasts.
    platform_refresh_grace_seconds: int = Field(default=30, ge=0, le=60)
    # Service tokens (I13): each service signs the tokens it sends to another's internal routes with its own Ed25519
    # key (base64url private text, kid e.g. "svc-agents-1"). Unset in dev, a key derived from a public seed is used
    # under kid "svc-dev"; outside dev an unset key refuses to start.
    service_signing_key: SecretStr | None = None
    service_signing_kid: str = "svc-dev"
    # The services allowed to call this one's internal routes: kid -> {"service": name, "x": base64url public key}.
    # A token's `sub` must name the service its kid is bound to.
    service_public_keys: dict[str, dict[str, str]] = Field(default_factory=dict[str, dict[str, str]])
    # The `area:action` scopes each calling service may hold in its tokens to this one (ops_access). A token listing a
    # scope its service is not given here is refused, so no service can mint itself more than this.
    # Every service-to-service call is on a public route, so each caller's needs are listed here.
    service_scopes: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "scanner": ["files:decide"],
            # runner-service sends a running code operation's calls back to tools-service.
            "runner": ["tools:run"],
            # documents:view, documents:run: kb-service indexes each file of a source from its reading in
            # documents-service. audit:create: its relay writes its settings changes to the account's audit log.
            # knowledge:run: a source's sync reaches the addresses the source names (a crawled site) through tools.
            # settings:view: a base shows its owner by name, which platform-service gives for an email or user id.
            "kb": [
                "files:view",
                "files:create",
                "files:edit",
                "agents:view",
                "documents:view",
                "documents:run",
                "audit:create",
                "knowledge:run",
                "settings:view",
                # events:emit: it reports a source that keeps failing as a service event.
                "events:emit",
            ],
            # The workflow worker reads a file an Extract from file step names.
            # It also stores the attachments of mail that starts a workflow.
            # deployments:run: it reads the IMAP mailboxes workflows watch through tools-service.
            # settings:view: its memory sweep reads the tenant's memoryRetentionDays policy on platform-service.
            # documents:view, documents:run: the Extract from file step reads a file through documents-service and a
            # workflow save pins its document type versions there.
            # documents:delete: the system workflow on the file-deleted trigger purges what was derived from the file.
            # documents:edit: a Save typed values step saves what a person typed in a task, named as enteredBy.
            # files:edit: a Save data on file step records what was read on the file.
            # files:view: the Files changed trigger reads its watched folder's events after each check.
            # files:check: kept for checks on a schedule (planned); the trigger asks no check today.
            "agents": [
                "files:view",
                "files:create",
                "files:edit",
                "files:check",
                "knowledge:view",
                "tools:view",
                # connections:view: the Tools page's app state for the person it lists for, claimed only on that read.
                "connections:view",
                "deployments:run",
                "settings:view",
                "documents:view",
                "documents:run",
                "documents:edit",
                "documents:delete",
                # secrets_egress:manage: an approved held host joins the tenant's allow-list in tools-service;
                # claimed only on that call (GatewayClient.egress_host_decision).
                "secrets_egress:manage",
                # audit:create: its relay writes a schedule's save and clear to the account's audit log.
                "audit:create",
                # models:budgets: it creates a conversation's or run's budget in models-service before the first call.
                "models:budgets",
                # tools:approve: it alone asks tools-service to decide a call for a review and to mint its approval.
                "tools:approve",
                # access:view: platform-service's access check, asked whether the person a reply runs for may still use
                # the agent, before the reply reads words they added to it; claimed only by that check's own client.
                "access:view",
            ],
            # deployments:view: it reads a mailbox's reply sender when a send_reply names the mailbox.
            # settings:view: a tool module publish reads the team's publishReview live.
            # cases:view, cases:create: the open_case tool opens a case in the caller's team.
            # events:emit: it reports tool access and module review requests as service events.
            # tools:publish: its seed opens the reviews of module versions waiting for one, on the publisher's behalf;
            # agents-service takes that token only for a tool module of the team it is scoped to.
            # files:view, documents:view, documents:run: the read_file and read_document tools read a file of the
            # caller's team through documents-service.
            # files:letters: the document tools make, edit and read a written item for the person asking. It opens
            # only the written document routes, and those only with that person's acting-for token; tools-service
            # holds no files:create, so it makes no other file.
            # agents:view: an app's "who uses it" asks agents-service which of the team's agents and workflows use its
            # tools, before a team admin turns it off. knowledge:view: search_knowledge searches the calling
            # team's knowledge bases through kb-service. skills:view and the create cells: the team MCP address
            # offers the team's skills as prompts and lists and installs templates, each token holding only the
            # cells the person it calls for holds (mcp_tools.py). workflows:run: an MCP link starts a workflow's live
            # version for the signed-in person, held only when that person holds it, with their acting-for token.
            # agents:view: the alias list says how many agents name each alias (GET /v1/model-alias-uses).
            # audit:create: its relay writes changes to the shared default model to the install account's audit log.
            "models": ["agents:view", "audit:create"],
            "tools": [
                "agents:view",
                "knowledge:view",
                "workflows:view",
                "deployments:view",
                "settings:view",
                "cases:view",
                "cases:create",
                "events:emit",
                "tools:publish",
                "files:view",
                "files:letters",
                "documents:view",
                "documents:run",
                "skills:view",
                "agents:create",
                "skills:create",
                "workflows:create",
                "guardrails:create",
                "workflows:run",
                # audit:create: its relay writes a tool made to ask first at once to the account's audit log.
                "audit:create",
                # access:view: platform-service's access check, asked when a request is decided whether its asker
                # holds Approvals decide there now (modules/policy.py `OwnRequests`).
                "access:view",
                # risk:manage: its system tool hands an AI Risk review decided in the Reviews queue back to
                # platform-service, which checks the deciding person's own cells.
                "risk:manage",
                # access:create: the assistant's invite_people adds people to the team for the person who asks. Each
                # token holds it only when that person does, and platform-service checks their own cells again.
                "access:create",
            ],
            # events:emit: it reports a deleted file as a service event, which purges what was derived from it, and a
            # watched folder's finished check. tools:view, tools:run: a watched folder's check reads the source
            # through tools-service with the team's sign-in, as kb-service does. audit:create: its relay writes
            # changes to watched folders to the account's audit log.
            # workflows:view: the Watched folders list and Stop watching ask which workflows use a watch.
            "files": ["events:emit", "tools:view", "tools:run", "audit:create", "workflows:view"],
            # files:view, files:edit: documents-service reads the bytes it reads from as the caller's team and keeps a
            # sample's file with a reference; settings:view: the extractionFloor policy.
            # events:emit: it reports a person's correction as a service event, which saves it on the file.
            # tools:view: it reads the document type templates of the plugins on for the caller's team.
            # workflows:view: before a document type is deleted it asks agents-service which workflows read it.
            # audit:create: its relay writes who read, corrected or confirmed a document to the account's audit log.
            "documents": [
                "audit:create",
                "files:view",
                "files:create",
                "files:edit",
                "settings:view",
                "events:emit",
                "tools:view",
                "workflows:view",
            ],
            # workflows:view: it reads a team's runs in progress and live workflows before the team is deleted or its
            # workspace closed. connections:delete: a member removed from a team has their own accounts on its
            # apps deleted in tools-service. tools:create, agents:create: a new team's defaults are written
            # by each service when platform-service reports the team. events:emit: an AI Risk review request is
            # reported to agents-service as a service event, which starts the risk_review workflow.
            "platform": ["workflows:view", "connections:delete", "tools:create", "agents:create", "events:emit"],
        }
    )
    # Scopes a service holds at one callee only, on top of service_scopes: callee name to caller to scopes.
    # agents-service reports withheld and rejected answers to kb-service; documents-service reads a written document
    # from files-service to make a download of it.
    service_scopes_at: dict[str, dict[str, list[str]]] = Field(
        default_factory=lambda: {
            "kb": {"agents": ["events:emit"]},
            "files": {"documents": ["files:letters"]},
        }
    )
    # The embed app's own origins (apps/embed), such as https://ops.bank.example. A widget request from one of
    # them speaks for the bank page its session names; nothing in the request (Host, X-Forwarded-Host) can add one.
    embed_origins: list[str] = Field(default_factory=list[str])
    # The proxies a request may pass through on its way here, as CIDRs (ops_service_kit.client_address): a request from
    # one of them is counted as the right-most X-Forwarded-For entry outside them, so everyone behind Caddy or the
    # embed app is not counted as one address; any other request is counted as its own peer, whatever it forwards.
    # Read by every limit counted per address: hosted form submissions (agents-service) and assistant
    # registrations and sign-in starts (platform-service). Set per deploy: the compose network, or Fly's private one.
    forms_trusted_proxies: list[str] = Field(default_factory=lambda: ["127.0.0.1/32"])
    gateway_sub: str = "runtime:local"
    # Calls one person (or API key) may make to one tool operation in a minute, beside the operation's own limit for
    # everyone, so one caller cannot spend a team's whole count. A run acting for nobody is held by the operation's
    # limit alone: agents-service is the one caller of every such run in a tenant.
    tools_rate_per_caller_per_min: int = Field(default=30, ge=1)
    opa_url: str = "http://127.0.0.1:8181"
    # make/env.mk's OPS_INFRA: "external" in the devcontainer, where PostgreSQL and OPA are compose side containers and
    # there is no docker: tests start a private OPA from the `opa` on PATH, or share the side container (opa_server.py).
    infra: str = ""
    # The review service signs approval tokens with this HMAC key; the gateway hands it to OPA, which verifies them.
    review_key: SecretStr = SecretStr(_DEV_REVIEW_KEY)
    review_token_ttl_seconds: int = 900
    # agents-service alone signs and verifies with this HMAC key: the step-up, widget-session and resume-link tokens it
    # hands a person. It is never the review key, so nothing agents holds signs an approval the gateway accepts.
    session_token_key: SecretStr = SecretStr(_DEV_SESSION_TOKEN_KEY)
    # agents-service's Reviews list, Overview counts and a task's place merge three sources (graph threads, publish
    # requests, waiting workflow runs) in Python before paging, so each source reads at most this many rows, newest
    # first after the open ones; a source at the cap is logged as `review_source_capped`, and its older rows are left
    # off the list. At most 1000: the kept threads' ids are one `IN` list, under SQL Server's 2100 parameters.
    review_list_rows_per_source: int = Field(default=1000, ge=1, le=1000)
    # An expired approval token is renewed from its recorded approvals while they are younger than this; older, the
    # call needs a fresh review (durability-failure-and-audit.md, approval expiry).
    approval_renewal_max_age_seconds: int = 86400
    # Dev only: an agent or workflow publish request is approved as it is made, so one person can take a draft live.
    # Ignored outside dev, where publishing waits for a reviewer.
    registry_auto_approve: bool = True
    dev_user_name: str = "James Richardson"
    dev_user_email: str = "j.richardson@harborpine.example"
    # Dev only: the access policies the dev caller's identity carries, as a platform token would, e.g.
    # OPS_DEV_POLICIES='{"stepUp": true}'. Empty: every policy at its default.
    dev_policies: dict[str, Any] = Field(default_factory=dict[str, Any])

    @model_validator(mode="before")
    @classmethod
    def _endpoints_from_addresses(cls, data: Any) -> Any:
        # OPS_AGENTS_URL alone makes the agents endpoint, so a deploy that names only addresses keeps working; an
        # endpoint's own URL wins when both are given.
        if not isinstance(data, dict):
            return data
        values = cast(dict[str, Any], data)
        for name in ENDPOINTS:
            address, endpoint = values.get(f"{name}_url"), values.get(name)
            if address and endpoint is None:
                values[name] = {"url": address}
            elif address and isinstance(endpoint, dict) and "url" not in endpoint:
                values[name] = {**cast(dict[str, Any], endpoint), "url": address}
        return values

    @model_validator(mode="after")
    def _addresses_from_endpoints(self) -> Settings:
        # Code that still reads `<name>_url` sees an endpoint set the other way.
        for name in ENDPOINTS:
            endpoint: Endpoint | None = getattr(self, name)
            if endpoint is not None and getattr(self, f"{name}_url") is None:
                setattr(self, f"{name}_url", endpoint.base)
        return self

    def endpoint(self, name: str) -> Endpoint:
        """The endpoint of a service this process calls. ValueError naming its setting when it is unset: an address
        never falls back to this machine."""
        if name not in ENDPOINTS:
            raise ValueError(f"Settings has no endpoint {name!r}; the endpoints are {', '.join(ENDPOINTS)}")
        found: Endpoint | None = getattr(self, name)
        if found is None:
            raise ValueError(f"{endpoint_env(name)} is not set")
        return found

    @property
    def identity_endpoints(self) -> tuple[str, ...]:
        """The endpoints a process needs to resolve its callers: platform-service's internal port when callers sign
        in, none with the fixed dev user."""
        return ("platform_internal",) if self.auth_mode == "platform" else ()

    def require(self, *names: str) -> None:
        """Exits naming each endpoint that is unset. The shared start (`serve.prepare`) calls it with the service's
        `endpoints` before anything opens."""
        unknown = [n for n in names if n not in ENDPOINTS]
        if unknown:
            raise ValueError(f"Settings has no endpoint {', '.join(unknown)}")
        missing = [endpoint_env(n) for n in names if getattr(self, n) is None]
        if missing:
            raise SystemExit(f"{', '.join(missing)} must be set: this process cannot run without the service it names")

    @field_validator("prices")
    @classmethod
    def _prices_that_can_bill(cls, v: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        # A price below zero, or one that is no number, would be written on an alias and bill calls at it.
        for alias, entry in v.items():
            for key in sorted(PRICE_KEYS & entry.keys()):
                try:
                    price = Decimal(entry[key])
                except InvalidOperation:
                    price = None
                if price is None or not price.is_finite() or price < 0:
                    raise ValueError(
                        f"OPS_PRICES entry {alias!r} gives {key} {entry[key]!r}; a price is a number, zero or more"
                    )
        return v

    def unread_price_keys(self) -> list[tuple[str, str]]:
        """Each (alias, key) of OPS_PRICES no code reads. They do not stop a start, since an install may hold one."""
        return [
            (alias, key) for alias, entry in sorted(self.prices.items()) for key in sorted(entry.keys() - PRICE_KEYS)
        ]

    @field_validator("embedding_width")
    @classmethod
    def _indexable_width(cls, v: int) -> int:
        if not 1 <= v <= MAX_EMBEDDING_WIDTH:
            raise ValueError(
                f"OPS_EMBEDDING_WIDTH is {v}; a vector index takes at most {MAX_EMBEDDING_WIDTH} dimensions. Ask the "
                "embedding model for a narrower vector (OpenAI's text-embedding-3 models take a width)."
            )
        return v

    @field_validator("telemetry_endpoint")
    @classmethod
    def _collector_base_address(cls, value: str | None) -> str | None:
        # No message here repeats the value: a refused address can hold a password or a token.
        if value is None:
            return None
        # Read from the value as given: urlsplit drops a tab, a line break and what leads the address before it parses.
        if any(each.isspace() or not each.isprintable() for each in value):
            raise ValueError("must carry no space or control character")
        try:
            parts = urlsplit(value)
            parts.port  # noqa: B018  # reading it raises on a port that is not a number
        except ValueError:
            raise ValueError("must be an http or https address") from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http or https address")
        if parts.username is not None or parts.password is not None:
            raise ValueError("must carry no user name or password")
        if "?" in value or "#" in value:
            raise ValueError("must carry no query string or fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _width_fits_the_column(self) -> Settings:
        if self.database_url.startswith("mssql") and self.embedding_width > MSSQL_EMBEDDING_WIDTH:
            raise ValueError(
                f"OPS_EMBEDDING_WIDTH is {self.embedding_width}; on SQL Server a vector has at most "
                f"{MSSQL_EMBEDDING_WIDTH} dimensions. Ask the embedding model for a narrower vector."
            )
        return self

    @field_validator("bind_host")
    @classmethod
    def _every_address(cls, value: str) -> str:
        # uvicorn hands the host to asyncio's create_server, where an empty host opens one socket per address family.
        return "" if value == "*" else value

    @model_validator(mode="after")
    def _refuse_dev_auth_outside_dev(self) -> Settings:
        # The fixed dev user exists for the walking skeleton only (spec 17 section 5, Auth).
        if self.auth_mode == "dev" and self.environment != "dev":
            raise ValueError(f"auth_mode 'dev' is refused when environment is {self.environment}")
        key = self.secrets_key.get_secret_value()
        if len(key) != 64 or any(c not in "0123456789abcdefABCDEF" for c in key):
            raise ValueError("secrets_key must be 64 hex characters (an AES-256 key)")
        if self.environment not in ("dev", "test") and self.credential_store == "memory":
            raise ValueError("credential_store 'memory' is for dev and test only; its values are lost on restart")
        if self.environment != "dev" and self.signin_fetch_local:
            raise ValueError("signin_fetch_local is for dev only; elsewhere provider fetches reach public https only")
        if self.environment != "dev" and self.models_fake_openai_url:
            raise ValueError("models_fake_openai_url is for dev only; elsewhere model calls go to the real provider")
        if self.environment != "dev" and self.egress_resolve:
            raise ValueError("egress_resolve is for dev only; outside dev, names resolve through DNS")
        faults = self.engine_fault_kill_after_node is not None or self.engine_fault_ignore_recorded
        if self.environment not in ("dev", "test") and faults:
            raise ValueError("engine_fault_* settings are for dev and test only; they break crash recovery on purpose")
        if self.environment not in ("dev", "test") and self.email_fault_fail_subject:
            raise ValueError("email_fault_fail_subject is for dev and test only; it fails mail on purpose")
        if self.environment != "dev" and "seed_dir" not in self.model_fields_set:
            self.seed_dir = None
        if self.seed_dir is not None and not self.seed_dir.is_dir():
            raise ValueError(f"seed_dir {self.seed_dir} does not exist")
        return self

    @field_validator("flags", mode="before")
    @classmethod
    def _flag_list(cls, value: object) -> object:
        # An operator writes names separated by commas; the JSON list form the other list settings use reads too.
        if isinstance(value, str):
            text = value.strip()
            return json.loads(text) if text.startswith("[") else [n.strip() for n in text.split(",") if n.strip()]
        return value

    @model_validator(mode="after")
    def _known_flags(self) -> Settings:
        check_flags(self.flags)
        return self

    @property
    def feature_flags(self) -> Flags:
        """The install's flags; services read a flag only through this."""
        return Flags(frozenset(self.flags))

    @property
    def plugin_folders(self) -> list[str]:
        """Every plugin folder to load: each built-in plugin not replaced by a folder of the same name in plugins_dir or
        plugin_paths (a developer's working copy wins over the built-in one), then each folder in plugins_dir (hidden
        ones and caches skipped), then plugin_paths."""
        dropped = _folders(self.plugins_dir)
        names = {_package_of(f) for f in dropped} | {_package_of(Path(p)) for p in self.plugin_paths}
        builtin = [f for f in _folders(self.builtin_plugins_dir) if f.name not in names]
        return [*(str(f) for f in builtin), *(str(f) for f in dropped), *self.plugin_paths]

    @property
    def plugins(self) -> bool:
        """Whether this install has any plugin: one in the plugins folder, a developer's plugin path, or an installed
        plugin package. With none, no plugin is read, no plugin route is mounted and kb-service calls no tool."""
        return bool(self.plugin_folders) or _installed_plugins()

    @model_validator(mode="after")
    def _call_inside_its_reservation(self) -> Settings:
        if self.models_call_deadline_s >= self.models_reservation_seconds:
            raise ValueError(
                f"models_call_deadline_s ({self.models_call_deadline_s:g}) must be below models_reservation_seconds "
                f"({self.models_reservation_seconds}): a reservation that lapses mid-call frees budget the call spends"
            )
        return self

    @model_validator(mode="after")
    def _signup_and_reserved_tenant(self) -> Settings:
        if self.public_signup and self.tenancy_mode == "single":
            raise ValueError("public_signup is on, but tenancy_mode is single: sign-up makes accounts, set multi")
        if self.public_signup and self.mail_provider == "none":
            raise ValueError("public_signup is on, but mail_provider is none: sign-up mails a code, set a provider")
        if problem := reserved_problem(self.bootstrap_tenant_id, "bootstrap_tenant_id"):
            raise ValueError(problem)
        return self

    def scopes_at(self, callee: str) -> dict[str, list[str]]:
        """What each service may claim on `callee`'s routes."""
        here = self.service_scopes_at.get(callee, {})
        return {
            name: [*self.service_scopes.get(name, []), *here.get(name, [])] for name in {*self.service_scopes, *here}
        }

    @model_validator(mode="after")
    def _plugin_scopes(self) -> Settings:
        # kb-service reads a plugin's knowledge through tools-service. Its scope cap gains the two tools scopes
        # only when the install has plugins, so a kb token on an install without any can never act on a tool.
        if self.plugins and "service_scopes" not in self.model_fields_set:
            kb = self.service_scopes.get("kb", [])
            extra = [s for s in ("tools:view", "tools:run") if s not in kb]
            self.service_scopes = {**self.service_scopes, "kb": [*kb, *extra]}
        return self


def _folders(d: Path) -> list[Path]:
    return sorted(f for f in d.iterdir() if f.is_dir() and not f.name.startswith((".", "_"))) if d.is_dir() else []


def _package_of(folder: Path) -> str:
    """A plugin folder's package name, which names its built-in copy: the folder itself, or the one src/<package> of a
    whole project (a PLUGINS_DEV link to a working copy)."""
    found = sorted(p.parent.name for p in folder.glob("src/*/plugin.yaml"))
    return found[0] if not (folder / "plugin.yaml").exists() and len(found) == 1 else folder.name


def endpoint_env(name: str) -> str:
    """The environment name that sets an endpoint's address."""
    return f"OPS_{name.upper()}_URL"


def enter_scope(name: str, environment: Mapping[str, str]) -> None:
    """For the current context, the process is the service `name` and Settings() reads `environment` in place of the
    process's own, so several services in one process each keep their own values. Every task and thread started
    from the context inherits it (asyncio.create_task, asyncio.to_thread)."""
    _SCOPE.set((name, dict(environment)))


def scope() -> str | None:
    """The service the current context runs as when several share the process; None in a process of one service.
    What a module keeps once per process (a registry, a cached setting) it keeps once per scope."""
    held = _SCOPE.get()
    return held[0] if held is not None else None


class _PerScope[T]:
    def __init__(self, read: Callable[[], T]) -> None:
        self._read = read
        self._held: dict[str | None, T] = {}

    def __call__(self) -> T:
        key = scope()
        if key not in self._held:
            self._held[key] = self._read()
        return self._held[key]

    def cache_clear(self) -> None:
        self._held.clear()


def per_scope[T](read: Callable[[], T]) -> _PerScope[T]:
    """`read`, answered once per service: what `functools.cache` is to a process of one service, for a value read
    from settings, which a process that runs several services holds one of each."""
    return _PerScope(read)


def environment() -> Mapping[str, str]:
    """The environment the current context's Settings are read from: the scope's inside one, else the process's. For
    an entry point that hands each of several services its own (ops_mono); this module alone reads the process's."""
    held = _SCOPE.get()
    return held[1] if held is not None else os.environ


def named_env_value(name: str | None) -> str | None:
    """The trimmed value of the environment variable another setting names (a secret whose name varies by deploy, as
    OPS_PROVIDER_KEY_ENV names OPENAI_API_KEY); None when no name is given or the variable is unset or blank."""
    return environment().get(name, "").strip() or None if name else None


SESSION_TOKEN_KEY_MIN = 32
_PUBLIC_DEFAULTS = {
    "review_key": _DEV_REVIEW_KEY,
    "session_token_key": _DEV_SESSION_TOKEN_KEY,
    "secrets_key": _DEV_SECRETS_KEY,
}


class StartRefused(Exception):
    """A start refused in the product's own words: a sentence that names a setting or a revision and says what to do,
    with no value in it. An exit message and a log line print its text; any other error that stops a start is named by
    its type alone (`serve._said`), since its text is whatever a library put there."""


class KeyNotSet(StartRefused, ValueError):
    """A key still at its public default, or too short, outside dev."""


def require_keys(settings: Settings, *names: str) -> None:
    """Refuses to start a service outside dev while a key it uses still holds its public default. Called by each
    service that uses the key, so a service that does not use one is never handed it (`review_key`: tools-service;
    `session_token_key`: agents-service and its worker; `secrets_key`: tools-service, files-service, models-service,
    platform-service)."""
    if settings.environment == "dev":
        return
    for name in names:
        value = getattr(settings, name).get_secret_value()
        if value == _PUBLIC_DEFAULTS[name]:
            raise KeyNotSet(f"{name} must be set outside dev; the default is public")
        # Widget sessions, step-ups and resume links are HMACs under this key; a short one can be guessed.
        if name == "session_token_key" and len(value) < SESSION_TOKEN_KEY_MIN:
            raise KeyNotSet(f"{name} must be at least {SESSION_TOKEN_KEY_MIN} characters outside dev")


# Addresses of running services that make exports for the stack it starts (make/env.mk). A test whose Settings picked
# one up would call the shared stack, so its result would depend on whether that stack is up: an agents test read the
# publish policy from a stopped platform-service and held a publish it meant to apply, and a kb search test ranked by
# the stack's embedding model found a page its keywords no longer held.
STACK_SERVICE_ENV = ("OPS_PLATFORM_URL", "OPS_PLATFORM_INTERNAL_URL", "OPS_MODELS_URL", "OPS_MODELS_KEY")


def unanswered_endpoints(*names: str) -> None:
    """Gives each named endpoint an address nothing answers on, for a test run or a script that builds an app to read
    its routes: the app builds as it does on a stack, and a call it should never make fails at once instead of
    reaching a service that happens to run on this machine."""
    for name in names:
        os.environ[endpoint_env(name)] = "http://127.0.0.1:1"


# The live stack's database name; tests refuse it (testdb.refusal).
LIVE_DATABASE = "ops_runtime"


def litellm_import_switches() -> None:
    """Set before LiteLLM is first imported, through the environment, which is where it reads them: its price map is
    and its list of Anthropic beta headers are read from the copies it ships with, never fetched from GitHub, it loads
    no `.env` file from the working folder, and it downloads no tokenizer from Hugging Face: for a model named like one
    there (a Llama, say) it counts tokens with its default tokenizer, without a connection. An environment that sets a
    switch itself keeps its value."""
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS", "True")
    os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")


def migration_test_urls() -> tuple[str | None, str | None]:
    """OPS_TEST_DATABASE_URL, which make test sets to the throwaway database, and OPS_DATABASE_URL, which a service's
    Alembic env.py migrates whatever URL its caller holds (testdb.migration_refusal compares the two)."""
    return os.environ.get("OPS_TEST_DATABASE_URL"), os.environ.get("OPS_DATABASE_URL")


@contextmanager
def migrating(database_url: str) -> Generator[None]:
    """OPS_DATABASE_URL names `database_url` for the block, so a service's Alembic env.py migrates that database
    (ops_store.testing.prove_chain runs each proof in an empty database beside the suite's)."""
    before = os.environ.get("OPS_DATABASE_URL")
    os.environ["OPS_DATABASE_URL"] = database_url
    try:
        yield
    finally:
        if before is None:
            del os.environ["OPS_DATABASE_URL"]
        else:
            os.environ["OPS_DATABASE_URL"] = before


def worker_url(test_url: str | None, database_url: str | None, worker: str | None) -> str | None:
    """The pytest-xdist worker's copy of the test database, `<name>_<worker>` (scripts/test_db.py --workers), or None to
    change nothing: outside a worker, on SQLite, on the live database, or when the two URLs name different databases,
    so testdb.refusal still sees the pair it was given (a test that starts pytest inherits the worker's name)."""
    if not worker or not test_url or not test_url.startswith("postgresql"):
        return None
    test, given = urlsplit(test_url), urlsplit(database_url or "")
    name = test.path.lstrip("/")
    same = (test.hostname, test.port, name) == (given.hostname, given.port, given.path.lstrip("/"))
    if not same or name == LIVE_DATABASE:
        return None
    if not name.endswith(f"_{worker}"):
        name = f"{name}_{worker}"
    return urlunsplit(test._replace(path=f"/{name}"))


def use_worker_database() -> str | None:
    """Points OPS_DATABASE_URL and OPS_TEST_DATABASE_URL at this pytest-xdist worker's copy and returns it, or changes
    nothing (worker_url). Called first in a conftest's pytest_configure. Here because this module is the one place the
    environment is read or written (check_standards rule 4)."""
    url = worker_url(
        os.environ.get("OPS_TEST_DATABASE_URL"),
        os.environ.get("OPS_DATABASE_URL"),
        os.environ.get("PYTEST_XDIST_WORKER"),
    )
    if url is not None:
        os.environ["OPS_TEST_DATABASE_URL"] = url
        os.environ["OPS_DATABASE_URL"] = url
    return url


def isolate_from_stack() -> None:
    """Drops the running stack's service addresses from the environment before a test run builds any Settings, and
    names the fixed dev user for the run: no service takes it unless told to, and a test of sign-in asks for platform
    itself. Here because this module is the one place the environment is read or written (check_standards rule 4)."""
    for name in STACK_SERVICE_ENV:
        os.environ.pop(name, None)
    os.environ.setdefault("OPS_AUTH_MODE", "dev")


# The longest one test may run, set-up and teardown included, before the run ends itself (ops_store.hang_watch).
TEST_HANG_SECONDS = 300.0


def hang_watch_env(*, worker: bool) -> tuple[float, Path, str | None]:
    """What a test run's hang watch reads: one test's limit in seconds (OPS_TEST_HANG_SECONDS; 0 is off), the folder of
    this run in the system's temporary folder, and the test database's URL. The
    first process of a run names the folder and exports it as OPS_TEST_HANG_RUN, so its pytest-xdist workers, which
    pass `worker`, write beside it; a pytest started by a test is a first process again. Here because this module is
    the one place the environment is read or written (check_standards rule 4)."""
    seconds = float(os.environ.get("OPS_TEST_HANG_SECONDS") or TEST_HANG_SECONDS)
    run = os.environ.get("OPS_TEST_HANG_RUN") if worker else None
    if run is None:
        home = Path(tempfile.gettempdir()) / "ops-test-hang"
        run = str(home.resolve() / f"run-{os.getpid()}-{uuid.uuid4().hex[:8]}")
        os.environ["OPS_TEST_HANG_RUN"] = run
    return seconds, Path(run), os.environ.get("OPS_TEST_DATABASE_URL")


def throwaway_sql_server() -> bool:
    """Whether the tests' SQL Server is removed with its job (OPS_MSSQL_THROWAWAY_SERVER=1), so a scratch database
    may stay on it (ops_store.conformance.sql_server_database). Here because this module is the one place the
    environment is read or written (check_standards rule 4)."""
    return os.environ.get("OPS_MSSQL_THROWAWAY_SERVER") == "1"


def shared_default_on(settings: Settings) -> bool:
    """Whether every account may call the install's shared default model: on a company's own install, off when public
    sign-up is on (hosted), where each account brings its own key. The one owner of the fact is the sign-up setting."""
    return not settings.public_signup
