# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-999 A read the model could not finish goes to a person who must fill the required fields, sdk layer, step 2:
docs/usecases/documents-service/a-read-the-model-could-not.md. A developer confirms a notice whose reply the model
never finished through the Python SDK in sdk/python: the refusal is a Conflict that names the required fields still
empty, and nothing is confirmed. The fake model ends the notice's reply early on every ask, so no model is paid for."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import httpx
import unfinished_read as notice
from usecase_harness import ROOT, check, fake_openai, finish, in_team, kb, models

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import Conflict, OpsAI


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="uc999-sdk-") as tmp,
        fake_openai(notice.rules_folder(notice.RULES, Path(tmp) / "fake-model")) as fake,
        models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
        kb(Path(tmp) / "files", models_url=models_url, document_types=True) as knowledge,
        httpx.Client(base_url=knowledge.files_url, headers=in_team("team_ops"), timeout=60) as files,
        httpx.Client(base_url=knowledge.documents_url, headers=in_team("team_ops"), timeout=180) as documents,
    ):
        read = notice.read_it(files, documents)
        # The stack under test names the person by the team header alone, so the client carries it in its own http client.
        team_http = httpx.Client(headers=in_team("team_ops"), timeout=60)
        ops = OpsAI.anonymous("http://127.0.0.1", services={"documents": knowledge.documents_url}, http=team_http)

        # The docs page's snippet, as written there.
        docs = ops.raw.documents
        refused = None
        try:
            docs.documents_confirm_fields(read["id"], {"paths": ["case_no"], "revision": read["revision"]})
        except Conflict as error:
            refused = error
        after = docs.documents_get_extraction(read["id"])
        check(
            "2 the SDK raises Conflict naming case_no and debtor_name for a read the model never finished, and "
            "confirms nothing",
            refused is not None
            and refused.code == "required_fields_empty"
            and refused.details["fields"] == notice.REQUIRED
            and after["revision"] == read["revision"],
            {"refused": repr(refused), "details": getattr(refused, "details", None), "revision": after.get("revision")},
        )
    finish()


main()
