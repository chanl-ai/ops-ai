# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1401 set how a search chooses chunks and says nothing answers, api layer:
docs/usecases/kb-service/set-how-a-search-chooses-chunks.md, steps 1 to 5. The knowledge service on the target;
keyword search with no rerank, so no model decides the outcome."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch

DEFAULTS = {"chunksPerDocument": 3, "rerankThreshold": 1, "answerThreshold": 0.65, "answerMeaningThreshold": 0.45}
OUT_OF_RANGE = [
    ("chunksPerDocument", 0),
    ("chunksPerDocument", 6),
    ("rerankThreshold", -1),
    ("rerankThreshold", 11),
    ("answerThreshold", -0.1),
    ("answerThreshold", 1.1),
    ("answerMeaningThreshold", -0.1),
    ("answerMeaningThreshold", 1.1),
]
CASES = "\n\n".join(
    f"## Case {n}\n\nAn early repayment charge applies to this loan in case {n}."
    for n in ("one", "two", "three", "four", "five", "six")
)
HOURS = "## Opening hours\n\nBranches open at nine on weekdays. The weather forecast is posted at the desk."
# Every chunk about loans holds four of the five words searched for,
# so its keyword score is 0.8: over the default answer floor and under 0.9.
MOSTLY = "repayment charge on a loan case in Lisbon"
WEAKLY = "weather forecast tomorrow in Lisbon"


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        made = data(k.post("/v1/knowledge-bases", json={"name": run.name("loan-guide"), "owner": person("builder")}))
        path = f"/v1/knowledge-bases/{made['id']}"

        def save(**retrieval: Any) -> Any:
            return k.patch(path, json={"retrieval": retrieval})

        def retrieval() -> dict[str, Any]:
            return data(k.get(path))["retrieval"]

        def search(question: str) -> tuple[Any, list[str]]:
            """What the reply says of an answer, and the title of each chunk in it."""
            body = {"kbIds": [made["id"]], "question": question}
            found = data(k.post("/v1/knowledge-bases/search", json=body))
            return found.get("noAnswer"), [p["title"] for p in found["passages"]]

        first = {key: retrieval().get(key) for key in DEFAULTS}
        check("1 a new base has the four defaults", first == DEFAULTS, first)

        data(save(searchMode="keyword", rerank=False))
        # Each short section stays a chunk of its own, so one document gives six.
        data(k.patch(path, json={"sourceDefaults": {"joinSections": False}}))
        for title, text in (("Loan cases", CASES), ("Branch hours", HOURS)):
            data(k.post(f"{path}/pages", json={"title": title, "text": text}))
        counts = {"unset": len(search(MOSTLY)[1])}
        for most in (1, 5):
            data(save(chunksPerDocument=most))
            counts[str(most)] = len(search(MOSTLY)[1])
        check(
            "2 one document of six matching chunks gives three, then one, then five as the setting says",
            counts == {"unset": 3, "1": 1, "5": 5},
            counts,
        )

        answered, weak = search(MOSTLY), search(WEAKLY)
        check(
            "3 a question the base answers says so, and one its chunks only match weakly says nothing answers and "
            "still returns them",
            answered[0] is False and "Loan cases" in answered[1] and weak == (True, ["Branch hours"]),
            {"answered": answered, "weak": weak},
        )

        data(save(answerThreshold=0.9))
        raised = search(MOSTLY)
        check(
            "4 with the answer floor raised, the same question and the same chunks say nothing answers",
            answered[0] is False and raised == (True, answered[1]),
            {"before": answered, "after": raised},
        )

        before, wrong = retrieval(), []
        for key, value in OUT_OF_RANGE:
            res = save(**{key: value})
            error = (res.json().get("error") or {}) if res.status_code == 400 else {}
            if error.get("code") != "invalid_settings" or key not in error.get("message", ""):
                wrong.append((key, value, res.status_code, error))
        check(
            "5 a value past either end of a range is refused by the name of its setting, and nothing is saved",
            not wrong and retrieval() == before,
            {"not refused as expected": wrong, "saved": retrieval() != before},
        )
    finish()


if __name__ == "__main__":
    main()
