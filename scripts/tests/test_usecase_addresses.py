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

# A port variable read with a number as its default, a host with a literal port, or the database sign-in written out.
HAND_BUILT = [
    re.compile(r"""OPS_[A-Z_]+_PORT['"]\s*,\s*['"]?\d+"""),
    re.compile(r"OPS_[A-Z_]+_PORT\s*\?\?\s*\d+"),
    re.compile(r"(127\.0\.0\.1|localhost):\d{4,5}"),
    re.compile(r"ops:ops@"),
]

# The scripts whose literal address is not this run's stack, each with the reason.
EXEMPT = {
    "test-uc-111-ui.mjs": "drives its own `make up` at OPS_PORT_OFFSET=1000; the ports are that stack's",
    "test-uc-116-ui.mjs": "a made-up intranet origin, never called as a stack",
    "test-uc-733-ui.mjs": "a public URL handed to platform-service as a setting, never called",
    "test-uc-136-ui.mjs": "text inside a faked error answer",
}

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
    for path in sorted((ROOT / "docs" / "usecases").glob("*/scripts/*")):
        if not path.is_file() or path.name in EXEMPT:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if any(pattern.search(line) for pattern in HAND_BUILT):
                hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:120]}")
    assert not hits, (
        f"{len(hits)} hand-built addresses in {len({hit.split(':')[0] for hit in hits})} scripts; "
        "use service_url, pg_url or side_port (Python) or stackUrl, pgUrl or sidePort (Node):\n" + "\n".join(hits)
    )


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
