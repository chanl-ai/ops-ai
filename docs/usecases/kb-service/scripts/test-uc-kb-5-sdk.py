# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-5 work a knowledge base's unanswered questions, sdk layer:
docs/usecases/kb-service/work-a-bases-unanswered-questions.md, step 7, through `ops.raw.kb` in the Python and
TypeScript SDKs. Own kb-service; keyword search, so no model is called."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from usecase_harness import ROOT, check, finish, in_team, kb

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI

OWNER = "maya@harborpine.example"
MISS = "Can I pay a mortgage in bitcoin?"
TS_CHECK = """
import { OpsAI } from '%(sdk)s';
// The stack under test names the person by the team header alone, so the client brings its own fetch and no key.
const ops = new OpsAI({ baseUrl: 'http://127.0.0.1', services: { kb: '%(kb)s' }, team: 'team_ops', fetch: (...args) => fetch(...args) });
const open = await ops.raw.kb.knowledge_bases_list_unanswered({ path: { kb_id: '%(base)s' }, query: { status: ['open'] } });
console.log(JSON.stringify(open.data.map((q) => [q.question, q.count])));
"""


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-kb-5-sdk-") as tmp, kb(Path(tmp) / "files") as k:
        url = str(k.base_url).rstrip("/")
        team_http = httpx.Client(headers=in_team("team_ops"), timeout=60)
        ops = OpsAI.anonymous("http://127.0.0.1", services={"kb": url}, http=team_http)
        base = ops.knowledge.add_base("Payment pages", owner=OWNER)["id"]
        feed = ops.knowledge.add_source("Payment pages feed", [base])
        ops.knowledge.push(feed["id"], "wire-fees", title="Wire fees", text="An outgoing domestic wire costs 25 dollars.")
        ops.raw.kb.knowledge_bases_update(base, {"retrieval": {"searchMode": "keyword"}})
        for _ in range(2):
            ops.knowledge.search({"kbIds": [base], "question": MISS})

        opened = ops.raw.kb.knowledge_bases_list_unanswered(base, status=["open"])["data"]
        check(
            "7 the Python SDK reads the one open question, asked twice",
            [(q["question"], q["count"]) for q in opened] == [(MISS, 2)],
            opened,
        )

        sdk = ROOT / "sdk" / "typescript"
        subprocess.run(["npx", "tsc", "-p", "tsconfig.json"], cwd=sdk, check=True, capture_output=True)
        script = TS_CHECK % {"sdk": (sdk / "dist" / "index.js").as_posix(), "kb": url, "base": base}
        ran = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        seen = json.loads(ran.stdout or "[]") if ran.returncode == 0 else []
        check("7 the TypeScript SDK reads the same question and count", seen == [[MISS, 2]], seen or ran.stderr[-600:])
    finish()


main()
