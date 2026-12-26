"""Where a use case script gets a local address from. make/env.mk owns every port and the harness reads it
(docs/usecases/lib/usecase_harness.py, packages/usecase-runner/src/addresses.ts); a script that builds an address by
hand with a port of its own calls the default stack when the run is on an offset one (OPS_PORT_OFFSET). The scan
refuses a hand-built address in any script, and the rest hold `side_port` to make/env.mk's `mail_port` rule."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "docs" / "usecases" / "lib"))

import usecase_harness as harness  # noqa: E402

# A port variable read with a number as its default (bare or quoted), a host with a literal port, or the database
# sign-in written out.
HAND_BUILT = [
    re.compile(r"""OPS_[A-Z_]+_PORT['"]\s*,\s*['"]?\d+"""),
    re.compile(r"""OPS_[A-Z_]+_PORT\s*\?\?\s*['"]?\d+"""),
    re.compile(r"(127\.0\.0\.1|localhost):\d{4,5}"),
    re.compile(r"ops:ops@"),
]

# The literal addresses that are not this run's stack: the file, the address itself and the reason. Only that address
# is let through; any other hand-built address in the same file is still refused.
EXEMPT = [
    (
        "test-uc-111-ui.mjs",
        r"localhost:(4016|6477)|127\.0\.0\.1:97[01]0|ops:ops@localhost:6477",
        "its own `make up` at OPS_PORT_OFFSET=1000",
    ),
    ("test-uc-116-ui.mjs", r"127\.0\.0\.1:4611", "a made-up intranet origin, never called as a stack"),
    ("test-uc-733-ui.mjs", r"127\.0\.0\.1:8890", "a public URL handed to platform-service as a setting, never called"),
    ("test-uc-136-ui.mjs", r"localhost:3020", "text inside a faked error answer"),
]

# Where scripts and their shared browser helpers live (a line that is only a comment is not read), and the runner's
# own stack code, which names the same mail ports.
SCANNED = ["docs/usecases/*/scripts/*", "docs/usecases/lib/*.mjs"]
RUNNER = ROOT / "packages" / "usecase-runner" / "src" / "harness.ts"
MAIL_DEFAULT = re.compile(r"""OPS_(GREENMAIL|MAILPIT)_[A-Z_]*PORT\s*\?\?""")

# make/env.mk: the mail side services, each with the variable that names its port and the base it defaults to.
SIDE_PORTS = [
    ("greenmail-smtp", "OPS_GREENMAIL_SMTP_PORT", 3025),
    ("greenmail-imap", "OPS_GREENMAIL_IMAP_PORT", 3143),
    ("mailpit-smtp", "OPS_MAILPIT_SMTP_PORT", 1025),
    ("mailpit-http", "OPS_MAILPIT_HTTP_PORT", 8025),
]


@pytest.fixture
def bare_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """An environment that names no mail port, offset or infra mode, whatever the caller's shell holds."""
    for name in ["OPS_PORT_OFFSET", "OPS_INFRA", *(var for _, var, _ in SIDE_PORTS)]:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_no_use_case_script_builds_a_stack_address_by_hand() -> None:
    hits: list[str] = []
    for path in sorted(p for pattern in SCANNED for p in (ROOT).glob(pattern)):
        if not path.is_file():
            continue
        allowed = [re.compile(address) for name, address, _ in EXEMPT if name == path.name]
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if line.lstrip().startswith("//"):
                continue
            rest = line
            for address in allowed:
                rest = address.sub("", rest)
            if any(pattern.search(rest) for pattern in HAND_BUILT):
                hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:120]}")
    for number, line in enumerate(RUNNER.read_text(encoding="utf-8").splitlines(), start=1):
        if MAIL_DEFAULT.search(line):
            hits.append(f"{RUNNER.relative_to(ROOT)}:{number}: {line.strip()[:120]}")
    assert not hits, (
        f"{len(hits)} hand-built addresses in {len({hit.split(':')[0] for hit in hits})} files; "
        "use service_url, pg_url or side_port (Python) or stackUrl, pgUrl or sidePort (Node):\n" + "\n".join(hits)
    )


def test_the_database_port_follows_the_offset_unless_the_infrastructure_is_shared(bare_env: pytest.MonkeyPatch) -> None:
    """make/env.mk's `infra_port`: 5477 plus OPS_PORT_OFFSET, the base on OPS_INFRA=shared, OPS_PG_PORT first."""
    bare_env.delenv("OPS_PG_PORT", raising=False)
    bare_env.setenv("OPS_PORT_OFFSET", "100")
    assert harness.pg_url("ops_one", "postgresql") == "postgresql://ops:ops@localhost:5577/ops_one"
    bare_env.setenv("OPS_INFRA", "shared")
    assert harness.pg_url("ops_one", "postgresql") == "postgresql://ops:ops@localhost:5477/ops_one"
    bare_env.setenv("OPS_PG_PORT", "6477")
    assert harness.pg_url("ops_one", "postgresql") == "postgresql://ops:ops@localhost:6477/ops_one"


def test_an_empty_database_port_falls_back_to_the_default_plus_the_offset(bare_env: pytest.MonkeyPatch) -> None:
    """A variable exported with no value names no port."""
    bare_env.setenv("OPS_PG_PORT", "")
    bare_env.setenv("OPS_PORT_OFFSET", "100")
    assert harness.pg_url("ops_one", "postgresql") == "postgresql://ops:ops@localhost:5577/ops_one"


def test_a_named_converter_port_is_taken_over_the_offset(bare_env: pytest.MonkeyPatch) -> None:
    bare_env.delenv("OPS_DOCUMENTS_CONVERTER_URL", raising=False)
    bare_env.setenv("OPS_PORT_OFFSET", "100")
    bare_env.setenv("OPS_CONVERTER_PORT", "9780")
    assert harness.converter_url() == "http://127.0.0.1:9780"


@pytest.mark.parametrize(("name", "var", "base"), SIDE_PORTS)
def test_side_port_moves_by_a_tenth_of_the_offset(bare_env: pytest.MonkeyPatch, name: str, var: str, base: int) -> None:
    assert harness.side_port(name) == base
    bare_env.setenv("OPS_PORT_OFFSET", "100")
    assert harness.side_port(name) == base + 10


@pytest.mark.parametrize(("name", "var", "base"), SIDE_PORTS)
def test_side_port_takes_the_variable_over_the_offset(
    bare_env: pytest.MonkeyPatch, name: str, var: str, base: int
) -> None:
    bare_env.setenv("OPS_PORT_OFFSET", "100")
    bare_env.setenv(var, str(base + 7))
    assert harness.side_port(name) == base + 7


def test_side_port_stays_at_the_base_on_shared_infra(bare_env: pytest.MonkeyPatch) -> None:
    bare_env.setenv("OPS_PORT_OFFSET", "100")
    bare_env.setenv("OPS_INFRA", "shared")
    assert [harness.side_port(name) for name, _, _ in SIDE_PORTS] == [base for _, _, base in SIDE_PORTS]


def test_side_port_refuses_a_name_it_does_not_know(bare_env: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit):
        harness.side_port("mailpit")
