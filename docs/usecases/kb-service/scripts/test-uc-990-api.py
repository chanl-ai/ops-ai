# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-990 deleting a knowledge base frees its documents, api layer:
docs/usecases/kb-service/delete-a-knowledge-base-and-free.md. The knowledge and files services on the target; no model
is called."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch, until

PAGE = {"title": "Per diem", "text": "## Meals\n\nA traveller claims 40 dollars a day for meals."}


def main() -> None:
    with (
        scratch() as run,
        client("kb", "builder", run) as k,
        client("kb", "viewer") as viewer,
        client("files", "admin") as files,
    ):
        name = run.name("travel")
        kb = data(k.post("/v1/knowledge-bases", json={"name": name, "owner": person("builder")}))
        page = data(k.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=PAGE))

        def indexed() -> dict[str, Any] | None:
            got = data(k.get(f"/v1/items/{page['id']}")) or {}
            return got if got.get("status") == "indexed" else None

        item = until(indexed) or {}
        sources = [s for s in data(k.get("/v1/sources", params={"search": name}))["data"] if s["name"] == f"{name} pages"]
        check(
            "1 the page is indexed in the base's own pages source",
            bool(item) and len(sources) == 1,
            {"item": item.get("status"), "sources": [s["name"] for s in sources]},
        )
        src = sources[0]["id"] if sources else ""
        refused = viewer.delete(f"/v1/knowledge-bases/{kb['id']}")
        check(
            "2 a viewer cannot delete the base, and its pages source stays",
            refused.status_code == 403 and k.get(f"/v1/sources/{src}").status_code == 200,
            refused.status_code,
        )
        gone = k.delete(f"/v1/knowledge-bases/{kb['id']}")
        left = k.get(f"/v1/sources/{src}")
        check(
            "3 the builder deletes the base and its pages source goes with it",
            gone.status_code == 204 and left.status_code == 404,
            {"delete": gone.status_code, "text": gone.text[:200], "source": left.status_code},
        )
        freed = files.delete(f"/v1/files/{item.get('fileId')}")
        check(
            "4 the page's file is free to delete in Files",
            freed.status_code == 204,
            {"status": freed.status_code, "text": freed.text[:200]},
        )
    finish()


if __name__ == "__main__":
    main()
