"""A use case script that starts a stack of its own from the checkout (a child make with a numbered OPS_PORT_OFFSET)
gives that stack's console and embed their own Next build folders. Next's dev server takes a lock inside its build
folder and exits when another dev server holds it, so without them the second stack's console and embed never answer
while a default `make up` runs from the same checkout. Each folder's type globs sit in the app's committed tsconfig, or
Next rewrites the tracked file on start."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OWN_STACK = re.compile(r"OPS_PORT_OFFSET=\d+")
APPS = {"OPS_CONSOLE_DIST_DIR": "apps/console", "OPS_EMBED_DIST_DIR": "apps/embed"}


def own_stack_scripts() -> list[Path]:
    return sorted(
        p
        for p in (ROOT / "docs/usecases").glob("**/scripts/test-*")
        if p.is_file() and OWN_STACK.search(p.read_text(encoding="utf-8", errors="replace"))
    )


def folder(text: str, var: str) -> str | None:
    m = re.search(rf"{var}['\"]?\s*[:=]\s*['\"]([^'\"]+)['\"]", text)
    return m.group(1) if m else None


def test_a_script_starting_its_own_stack_gives_console_and_embed_their_own_build_folders() -> None:
    scripts = own_stack_scripts()
    assert scripts, "no use case script starts its own stack; the pattern no longer finds uc-111"
    problems = []
    for script in scripts:
        text = script.read_text(encoding="utf-8")
        rel = script.relative_to(ROOT)
        for var, app in APPS.items():
            dist = folder(text, var)
            if not dist:
                problems.append(f"{rel}: starts its own stack but sets no {var}")
                continue
            include = json.loads((ROOT / app / "tsconfig.json").read_text(encoding="utf-8"))["include"]
            for glob in (f"{dist}/types/**/*.ts", f"{dist}/dev/types/**/*.ts"):
                if glob not in include:
                    problems.append(f"{rel}: {app}/tsconfig.json does not include {glob}")
    assert not problems, "\n".join(problems)
