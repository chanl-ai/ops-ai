"""The words for a project with no risk level, by failure mode: a screen, the CLI or the audit log typing "Not assessed"
by hand beside risk_intake.UNRATED, so one place changes and the rest keep the old words; and the older words "Not
rated" still reaching people through the published OpenAPI document, the generated SDKs and the API changes page.
Reads the source files as text: the words are the contract, and there is no seam to call them through."""

from __future__ import annotations

from pathlib import Path

from ops_platform.risk_intake import UNRATED

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "apps" / "console" / "src").is_dir())
# Where a person reads the words: the console's screens, the CLI's lines and the service's own text. The console's
# mock data under lib/api/mock is a different thing (a model-risk tier) and is not a risk project's level.
SHOWN = [
    (ROOT / "apps/console/src", ("*.ts", "*.tsx")),
    (ROOT / "sdk/python/src/ops_ai/_cli", ("*.py",)),
    (ROOT / "services/platform-service/src", ("*.py",)),
]
PUBLISHED = [
    ROOT / "services/platform-service/openapi.json",
    ROOT / "sdk/typescript/src/generated/platform.ts",
    ROOT / "docs/architecture/migration/api-changes.md",
]


def _source_lines(folder: Path, patterns: tuple[str, ...]) -> list[tuple[Path, int, str]]:
    found: list[tuple[Path, int, str]] = []
    for pattern in patterns:
        for path in sorted(folder.rglob(pattern)):
            if "node_modules" in path.parts or "mock" in path.parts or path.name.endswith(".test.ts"):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                found.append((path, n, line))
    return found


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith(("#", "//", "*", "/*"))


def test_the_words_for_no_level_are_typed_once_in_risk_intake_and_read_from_it_everywhere_else() -> None:
    words = UNRATED[1]
    typed = [
        f"{path.relative_to(ROOT)}:{n}"
        for folder, patterns in SHOWN
        for path, n, line in _source_lines(folder, patterns)
        if words in line and not _is_comment(line) and path.name != "risk_intake.py"
    ]
    assert typed == [], f'"{words}" typed outside risk_intake.UNRATED: {typed}'


def test_the_older_words_not_rated_are_nowhere_a_person_or_a_generated_client_reads() -> None:
    older = [
        f"{path.relative_to(ROOT)}:{n}"
        for folder, patterns in SHOWN
        for path, n, line in _source_lines(folder, patterns)
        if "Not rated" in line
    ]
    older += [
        f"{path.relative_to(ROOT)}:{n}"
        for path in PUBLISHED + sorted((ROOT / "sdk/python/src/ops_ai/_generated").rglob("*.py"))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "Not rated" in line
    ]
    assert older == [], f'"Not rated" is still published: {older}'
