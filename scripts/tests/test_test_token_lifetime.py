"""Test tokens outlive the suite (ops_identity.testing): a module that mints its people's tokens at import, or in a
helper it calls at import, with a five-minute lifetime turns every request after minute five into a 401 that says
nothing about the code under test. By failure mode: a short-lived token minted against the wall clock coming back in
a test, and a scan that finds nothing because it reads nothing (first run on a file that breaks it)."""

from __future__ import annotations

import ast
from pathlib import Path

from ops_identity.testing import TEST_TOKEN_TTL_S

ROOT = Path(__file__).resolve().parents[2]
TESTS = [*sorted((ROOT / "services").glob("*/tests")), *sorted((ROOT / "packages").glob("*/tests"))]
MINTS = {"mint"}
# The product's service mint gives a token 60 seconds. A test mints through ops_identity.testing.service_token, whose
# life is TEST_TOKEN_TTL_S: a token minted inside a test is still in use many awaited steps later.
PRODUCT_MINT = "mint_service_token"
TEST_MINT = "service_token"
# Every finding names its cure.
PRODUCT = "the product's mint_service_token (60 s): use service_token from ops_identity.testing"
SERVICE_LIFE = "leave ttl_s out, service_token lasts TEST_TOKEN_TTL_S"
PERSON_LIFE = "pass ttl_s=TEST_TOKEN_TTL_S from ops_identity.testing, or fix the clock with now="
# Review approval tokens (tools-service) are minted inside the test that sends them, and their lifetime is the
# behaviour under test.
APPROVAL_KEYS = {"REVIEW_KEY"}


def _named(node: ast.expr) -> str:
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")


def _is_test_life(ttl: ast.expr) -> bool:
    return _named(ttl) == "TEST_TOKEN_TTL_S"


def _mints(tree: ast.AST, mint: str) -> list[tuple[ast.Call, list[ast.expr], dict[str | None, ast.expr]]]:
    """Each call of `mint` under any name it is imported as, and each `partial` wrapping it, on the wall clock (no
    `now`): the call, the mint's own positional arguments and its keywords."""
    names = {mint}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names |= {name.asname or name.name for name in node.names if name.name == mint}
    found: list[tuple[ast.Call, list[ast.expr], dict[str | None, ast.expr]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        wrapped = _named(node.func) == "partial" and bool(node.args) and _named(node.args[0]) in names
        if _named(node.func) not in names and not wrapped:
            continue
        kw = {k.arg: k.value for k in node.keywords}
        if "now" not in kw:
            found.append((node, node.args[1:] if wrapped else node.args, kw))
    return found


def _service_mints(tree: ast.AST) -> list[tuple[int, str]]:
    """Each use of the product's service mint under any name, and each test mint given a life that is not
    TEST_TOKEN_TTL_S, as (line, what)."""
    found: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            used = any(name.name == PRODUCT_MINT for name in node.names)
        elif isinstance(node, ast.Name | ast.Attribute):
            used = _named(node) == PRODUCT_MINT
        else:
            continue
        if used:
            found.setdefault(node.lineno, PRODUCT)
    for node, _, kw in _mints(tree, TEST_MINT):
        ttl = kw.get("ttl_s")
        if ttl is not None and not _is_test_life(ttl):
            found.setdefault(node.lineno, f"ttl_s={ast.unparse(ttl)}: {SERVICE_LIFE}")
    return sorted(found.items())


def _person_mints(tree: ast.AST) -> list[tuple[int, str]]:
    """Each person's token minted outside a test function (at import, or in a helper a module may call at import)
    whose life is a number under TEST_TOKEN_TTL_S or a name other than it, as (line, what)."""
    inside_tests = {
        id(n)
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef) and f.name.startswith("test_")
        for n in ast.walk(f)
    }
    found: dict[int, str] = {}
    for mint in sorted(MINTS):
        for node, args, kw in _mints(tree, mint):
            ttl = kw.get("ttl_s")
            if ttl is None or id(node) in inside_tests or _is_test_life(ttl):
                continue
            if any(isinstance(a, ast.Name) and a.id in APPROVAL_KEYS for a in args):
                continue
            if isinstance(ttl, ast.Constant) and isinstance(ttl.value, int) and ttl.value >= TEST_TOKEN_TTL_S:
                continue
            found.setdefault(node.lineno, f"ttl_s={ast.unparse(ttl)}: {PERSON_LIFE}")
    return sorted(found.items())


def offences(root: Path) -> list[str]:
    """Each service token a test file mints short (`_service_mints`) and each person's token minted short outside a
    test function (`_person_mints`), as `file:line: what: the cure`."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        where = path.relative_to(ROOT if path.is_relative_to(ROOT) else root.parent)
        listed = dict(_person_mints(tree)) | dict(_service_mints(tree))
        found += [f"{where}:{line}: {what}" for line, what in sorted(listed.items())]
    return found


def test_the_scan_finds_a_short_lived_token_on_the_wall_clock(tmp_path: Path) -> None:
    (tmp_path / "test_x.py").write_text(
        "HEADERS = mint(claims, PLATFORM, ttl_s=300)\n"
        "EXPIRED = mint(claims, PLATFORM, ttl_s=30, now=0)\n"
        "LONG = mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)\n"
        "def test_forged():\n    mint(claims, OTHER, ttl_s=60)\n"
    )
    assert offences(tmp_path) == [f"{tmp_path.name}/test_x.py:1: ttl_s=300: {PERSON_LIFE}"]


def test_the_scan_finds_the_products_mint_in_a_helper_and_inside_a_test(tmp_path: Path) -> None:
    (tmp_path / "test_y.py").write_text(
        "def headers(t):\n    return mint_service_token(KEY, service='agents', audience='tools', tenant_id=t)\n"
        "def test_sent_after_many_steps():\n    mint_service_token(KEY, service='agents', ttl_s=TEST_TOKEN_TTL_S)\n"
        "def lasting(t):\n    return service_token(KEY, service='agents', audience='tools', tenant_id=t)\n"
    )
    assert offences(tmp_path) == [f"{tmp_path.name}/test_y.py:{n}: {PRODUCT}" for n in (2, 4)]


def test_the_scan_finds_the_products_mint_under_another_name(tmp_path: Path) -> None:
    (tmp_path / "test_alias.py").write_text(
        "from ops_identity import mint_service_token as issue\n"
        "import ops_identity as identity\n"
        "def test_a():\n    issue(KEY, service='agents')\n"
        "def test_b():\n    identity.mint_service_token(KEY, service='agents')\n"
    )
    assert offences(tmp_path) == [f"{tmp_path.name}/test_alias.py:{n}: {PRODUCT}" for n in (1, 6)]


def test_the_scan_finds_a_short_life_wrapped_in_partial(tmp_path: Path) -> None:
    (tmp_path / "test_partial.py").write_text(
        "from functools import partial\n"
        "import functools\n"
        "from ops_identity.testing import service_token as token\n"
        "short = partial(token, KEY, ttl_s=60)\n"
        "brief = functools.partial(token, KEY, service='agents', ttl_s=LIFE)\n"
        "fine = partial(token, KEY, service='agents')\n"
    )
    assert offences(tmp_path) == [
        f"{tmp_path.name}/test_partial.py:4: ttl_s=60: {SERVICE_LIFE}",
        f"{tmp_path.name}/test_partial.py:5: ttl_s=LIFE: {SERVICE_LIFE}",
    ]


def test_the_scan_finds_a_service_token_life_that_is_not_the_test_life(tmp_path: Path) -> None:
    (tmp_path / "test_life.py").write_text(
        "def test_x():\n"
        "    service_token(KEY, service='agents', ttl_s=600)\n"
        "    service_token(KEY, service='agents', ttl_s=LIFE)\n"
        "    service_token(KEY, service='agents', ttl_s=TEST_TOKEN_TTL_S)\n"
        "    service_token(KEY, service='agents')\n"
        "    mint(claims, KEY, ttl_s=1, now=1000)\n"
    )
    assert offences(tmp_path) == [
        f"{tmp_path.name}/test_life.py:2: ttl_s=600: {SERVICE_LIFE}",
        f"{tmp_path.name}/test_life.py:3: ttl_s=LIFE: {SERVICE_LIFE}",
    ]


def test_the_scan_finds_a_persons_short_token_minted_under_another_name(tmp_path: Path) -> None:
    (tmp_path / "test_renamed.py").write_text(
        "from ops_policy import mint as issue\n"
        "import ops_policy as policy\n"
        "A = issue(claims, PLATFORM, ttl_s=300)\n"
        "B = policy.mint(claims, PLATFORM, ttl_s=300)\n"
        "C = issue(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)\n"
    )
    assert offences(tmp_path) == [f"{tmp_path.name}/test_renamed.py:{n}: ttl_s=300: {PERSON_LIFE}" for n in (3, 4)]


def test_the_scan_finds_a_persons_token_with_a_named_life(tmp_path: Path) -> None:
    (tmp_path / "test_named.py").write_text(
        "LIFE = 300\n"
        "A = mint(claims, PLATFORM, ttl_s=LIFE)\n"
        "def headers(ttl_s=300):\n    return mint(claims, PLATFORM, ttl_s=ttl_s)\n"
        "def at(ttl_s, now):\n    return mint(claims, PLATFORM, ttl_s=ttl_s, now=now)\n"
        "B = mint(claims, PLATFORM, ttl_s=identity.testing.TEST_TOKEN_TTL_S)\n"
        "C = mint(claims, PLATFORM, ttl_s=86400)\n"
        "def test_expiry():\n    mint(claims, PLATFORM, ttl_s=LIFE)\n"
    )
    assert offences(tmp_path) == [
        f"{tmp_path.name}/test_named.py:2: ttl_s=LIFE: {PERSON_LIFE}",
        f"{tmp_path.name}/test_named.py:4: ttl_s=ttl_s: {PERSON_LIFE}",
    ]


def test_the_scan_finds_a_persons_short_token_wrapped_in_partial(tmp_path: Path) -> None:
    (tmp_path / "test_wrapped.py").write_text(
        "from functools import partial\n"
        "import functools\n"
        "short = partial(mint, claims, PLATFORM, ttl_s=300)\n"
        "brief = functools.partial(mint, claims, PLATFORM, ttl_s=LIFE)\n"
        "fine = partial(mint, claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)\n"
        "review = partial(mint, REVIEW_KEY, ttl_s=60)\n"
    )
    assert offences(tmp_path) == [
        f"{tmp_path.name}/test_wrapped.py:3: ttl_s=300: {PERSON_LIFE}",
        f"{tmp_path.name}/test_wrapped.py:4: ttl_s=LIFE: {PERSON_LIFE}",
    ]


def test_no_test_mints_a_short_lived_token_on_the_wall_clock() -> None:
    assert len(TESTS) >= 6, f"the scan reads too few test folders: {TESTS}"
    found = [o for t in TESTS for o in offences(t)]
    assert found == [], "\n".join(found)
