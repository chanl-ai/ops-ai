# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-4 search several knowledge bases in one call, sdk layer:
docs/usecases/kb-service/search-several-bases-at-once.md, step 7, through the Python SDK in sdk/python and the
TypeScript SDK in sdk/typescript. Own kb-service; keyword search, so no model decides the outcome."""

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
QUESTION = "outgoing domestic wire costs"
HALF = "A domestic wire is taken at the branch."
TS_CHECK = """
import { OpsAI } from '%(sdk)s';
// The stack under test names the person by the team header alone, so the client brings its own fetch and no key.
const ops = new OpsAI({ baseUrl: 'http://127.0.0.1', services: { kb: '%(kb)s' }, team: 'team_ops', fetch: (...args) => fetch(...args) });
const found = await ops.knowledge.search({ kbIds: ['%(strict)s', '%(loose)s'], question: '%(question)s' });
console.log(JSON.stringify(found.passages.map((p) => p.kbId)));
"""


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-kb-4-sdk-") as tmp, kb(Path(tmp) / "files") as k:
        url = str(k.base_url).rstrip("/")
        team_http = httpx.Client(headers=in_team("team_ops"), timeout=60)
        ops = OpsAI.anonymous("http://127.0.0.1", services={"kb": url}, http=team_http)

        def base(name: str, floor: float, text: str) -> str:
            made = ops.knowledge.add_base(name, owner=OWNER)
            feed = ops.knowledge.add_source(f"{name} feed", [made["id"]])
            ops.knowledge.push(feed["id"], name, title=name, text=text)
            ops.raw.kb.knowledge_bases_update(made["id"], {"retrieval": {"searchMode": "keyword", "threshold": floor}})
            return made["id"]

        strict = base("Strict wire rules", 0.9, HALF)
        loose = base("Branch notes", 0.0, f"{HALF} Ask a teller.")
        alone = ops.knowledge.search({"kbIds": [strict], "question": QUESTION})["passages"]
        found = ops.knowledge.search({"kbIds": [strict, loose], "question": QUESTION})["passages"]
        check(
            "7 one Python call over both bases returns passages from the loose base only, each naming its base",
            not alone and bool(found) and {p["kbId"] for p in found} == {loose},
            {"strict alone": alone, "both": found},
        )

        sdk = ROOT / "sdk" / "typescript"
        subprocess.run(["npx", "tsc", "-p", "tsconfig.json"], cwd=sdk, check=True, capture_output=True)
        script = TS_CHECK % {
            "sdk": (sdk / "dist" / "index.js").as_posix(),
            "kb": url,
            "strict": strict,
            "loose": loose,
            "question": QUESTION,
        }
        ran = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        seen = json.loads(ran.stdout or "[]") if ran.returncode == 0 else []
        check(
            "7 the same call from TypeScript names the loose base only",
            bool(seen) and set(seen) == {loose},
            seen or ran.stderr[-600:],
        )
    finish()


main()
