# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1401 set how a search chooses chunks and says nothing answers, cli layer:
docs/usecases/kb-service/set-how-a-search-chooses-chunks.md, steps 9 to 12: `opsai kb set` and `opsai kb search`.
Own kb-service; keyword search with no rerank, so no model decides the outcome."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, finish, in_team, kb

CASES = "\n\n".join(
    f"## Case {n}\n\nAn early repayment charge applies to this loan in case {n}."
    for n in ("one", "two", "three", "four")
)
# Every chunk holds four of the five words searched for,
# so its keyword score is 0.8: over the default answer floor and under 0.9.
QUESTION = "repayment charge on a loan case in Lisbon"
# Each option: the setting it saves, a value in range, one past the end of its range, and the range -h names.
OPTIONS = {
    "--chunks-per-document": ("chunksPerDocument", 2, 6, "1 to 5"),
    "--rank-floor": ("rerankThreshold", 4, 11, "0 to 10"),
    "--answer-keyword-floor": ("answerThreshold", 0.7, 1.1, "0 to 1"),
    "--answer-meaning-floor": ("answerMeaningThreshold", 0.6, 1.1, "0 to 1"),
}


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-1401-cli-") as tmp, kb(Path(tmp) / "files") as k:
        config = Path(tmp) / "ops-config.json"
        kb_url = str(k.base_url).rstrip("/")
        profile = {"baseUrl": "http://127.0.0.1", "team": "team_ops", "anonymous": True, "services": {"kb": kb_url}}
        config.write_text(json.dumps({"profiles": {"local": profile}, "current": "local"}))
        env = {**os.environ, "OPS_CONFIG": str(config)}
        env.pop("VIRTUAL_ENV", None)

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            argv = ["uv", "run", "--quiet", "--project", str(ROOT / "sdk" / "python"), "opsai", "kb", *args]
            return subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=120)

        def opsai(*args: str) -> Any:
            ran = run(*args, "--json")
            return json.loads(ran.stdout) if ran.returncode == 0 else {"error": ran.stderr[-400:]}

        def search() -> tuple[Any, int]:
            # Over one base the command asks the query route, which sends noAnswer only when nothing answers.
            found = opsai("search", base, QUESTION)
            return found.get("noAnswer", found.get("error", False)), len(found.get("passages", []))

        base = str(opsai("create", "Loan guide", "--owner", "maya@harborpine.example").get("id"))
        # Each short section stays a chunk of its own, so one document gives four. The command has no option for it.
        apart = {"sourceDefaults": {"joinSections": False}}
        k.patch(f"/v1/knowledge-bases/{base}", json=apart, headers=in_team("team_ops")).raise_for_status()
        source = str(opsai("add-source", "Loan cases feed", "--kb", base).get("id"))
        opsai("push", source, "--name", "cases", "--title", "Loan cases", "--text", CASES)
        opsai("set", base, "--mode", "keyword", "--rerank", "off")

        given = [word for option, (_, value, _, _) in OPTIONS.items() for word in (option, str(value))]
        said = opsai("set", base, *given)
        saved = opsai("show", base).get("retrieval", {})
        wanted = {key: value for key, value, _, _ in OPTIONS.values()}
        check(
            "9 one command saves all four settings, and the base shows them",
            {key: saved.get(key) for key in wanted} == wanted,
            {"set": said.get("error", "saved"), "shown": {key: saved.get(key) for key in wanted}},
        )

        answered = search()
        opsai("set", base, "--answer-keyword-floor", "0.9")
        raised = search()
        check(
            "10 two chunks a document answer the question, and with the answer floor raised they do not",
            (answered, raised) == ((False, 2), (True, 2)),
            {"before": answered, "after": raised},
        )

        wrong = []
        for option, (key, _, beyond, _) in OPTIONS.items():
            ran = run("set", base, option, str(beyond))
            if ran.returncode == 0 or "invalid_settings" not in ran.stderr or key not in ran.stderr:
                wrong.append((option, ran.returncode, ran.stderr[-200:]))
        check(
            "11 a value out of range exits non-zero with the service's own refusal, naming the setting",
            not wrong,
            wrong,
        )

        told = " ".join(run("set", "-h").stdout.split())
        # The limit has to stand in the option's own help, before the next option starts.
        silent = [o for o, (*_, limits) in OPTIONS.items() if not re.search(rf"{o} (?:(?!--).)*\b{limits}\b", told)]
        check("12 the help of each option names its limits", not silent, {"no limits named": silent})
    finish()


main()
