# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1401 set how a search chooses chunks and says nothing answers, sdk layer:
docs/usecases/kb-service/set-how-a-search-chooses-chunks.md, steps 6 to 8, through the Python SDK in sdk/python and the
TypeScript SDK in sdk/typescript. Own kb-service; keyword search with no rerank, so no model decides the outcome."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import ROOT, check, finish, in_team, kb

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI
from ops_ai.errors import BadRequest

OWNER = "maya@harborpine.example"
CASES = "\n\n".join(
    f"## Case {n}\n\nAn early repayment charge applies to this loan in case {n}."
    for n in ("one", "two", "three", "four")
)
# Every chunk holds four of the five words searched for,
# so its keyword score is 0.8: over the default answer floor and under 0.9.
QUESTION = "repayment charge on a loan case in Lisbon"
KEYWORD = {"searchMode": "keyword", "rerank": False}
# Each short section stays a chunk of its own, so one document gives four.
APART = {"sourceDefaults": {"joinSections": False}}
# What both languages must see: [noAnswer, chunks] with two chunks a document, then with the answer floor raised.
EXPECTED = [[False, 2], [True, 2]]
TS_CHECK = """
import { OpsAI } from '%(sdk)s';
// The stack under test names the person by the team header alone, so the client brings its own fetch and no key.
const services = { kb: '%(kb)s' };
const ops = new OpsAI({ baseUrl: 'http://127.0.0.1', services, team: 'team_ops', fetch: (...args) => fetch(...args) });
const base = await ops.knowledge.addBase('Loan guide in TypeScript', { owner: '%(owner)s' });
await ops.raw.kb.knowledge_bases_update({ path: { kb_id: base.id }, body: %(apart)s });
await ops.knowledge.addPage(base.id, 'Loan cases', %(text)s);
const save = (retrieval) => ops.raw.kb.knowledge_bases_update({ path: { kb_id: base.id }, body: { retrieval } });
const search = async () => {
  const found = await ops.knowledge.search({ kbIds: [base.id], question: '%(question)s' });
  return [found.noAnswer, found.passages.length];
};
await save({ ...%(keyword)s, chunksPerDocument: 2 });
const answered = await search();
await save({ answerThreshold: 0.9 });
const raised = await search();
const said = (e) => ({ kind: e.constructor.name, code: e.code, message: e.message });
const refused = await save({ chunksPerDocument: 6 }).then(() => null, said);
console.log(JSON.stringify({ seen: [answered, raised], refused }));
"""


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-1401-sdk-") as tmp, kb(Path(tmp) / "files") as k:
        url = str(k.base_url).rstrip("/")
        team_http = httpx.Client(headers=in_team("team_ops"), timeout=60)
        ops = OpsAI.anonymous("http://127.0.0.1", services={"kb": url}, http=team_http)
        base = ops.knowledge.add_base("Loan guide in Python", owner=OWNER)["id"]
        ops.raw.kb.knowledge_bases_update(base, APART)
        ops.knowledge.add_page(base, "Loan cases", CASES)

        def save(**retrieval: Any) -> Any:
            return ops.raw.kb.knowledge_bases_update(base, {"retrieval": retrieval})

        def search() -> list[Any]:
            found = ops.knowledge.search({"kbIds": [base], "question": QUESTION})
            return [found["noAnswer"], len(found["passages"])]

        save(**KEYWORD, chunksPerDocument=2)
        answered = search()
        save(answerThreshold=0.9)
        seen = [answered, search()]
        check(
            "6 from Python, two chunks a document answer the question, and with the answer floor raised they do not",
            seen == EXPECTED,
            seen,
        )
        refused: Any = None
        try:
            save(chunksPerDocument=6)
        except BadRequest as e:
            refused = (e.code, e.message)
        check(
            "7 from Python, six chunks a document is refused as invalid_settings, naming the setting",
            refused is not None and refused[0] == "invalid_settings" and "chunksPerDocument" in refused[1],
            refused or "saved",
        )

        sdk = ROOT / "sdk" / "typescript"
        subprocess.run(["npx", "tsc", "-p", "tsconfig.json"], cwd=sdk, check=True, capture_output=True)
        script = TS_CHECK % {
            "sdk": (sdk / "dist" / "index.js").as_posix(),
            "kb": url,
            "owner": OWNER,
            "text": json.dumps(CASES),
            "question": QUESTION,
            "keyword": json.dumps(KEYWORD),
            "apart": json.dumps(APART),
        }
        ran = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        out = json.loads(ran.stdout) if ran.returncode == 0 else {}
        said = out.get("refused") or {}
        check(
            "8 from TypeScript, the same two searches and the same refusal",
            out.get("seen") == EXPECTED
            and (said.get("kind"), said.get("code")) == ("BadRequest", "invalid_settings")
            and "chunksPerDocument" in said.get("message", ""),
            out or ran.stderr[-600:],
        )
    finish()


main()
