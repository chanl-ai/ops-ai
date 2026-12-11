"""Proposal spec tool.

    python proposal.py validate proposal.yaml           check the YAML, the data references and the clause ids
    python proposal.py schema                          write schema/proposal.schema.json from the block definitions
    python proposal.py prompt                          write ai-prompt.txt (schema, two examples, the task)
    python proposal.py preview proposal.yaml [--brand harbor]   write out/<brand>/proposal.html
    python proposal.py export proposal.yaml [--brand harbor]    html, pdf, deck, letter, workbook, each with a PDF and PNGs
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import validate as V
from blockdefs import spec_schema

HERE = Path(__file__).resolve().parent
TASK = "Write a proposal for Cedar Mill Hardware: a $250,000 term loan over 60 months, with the three covenants, and include the standard collateral clause."


def cmd_validate(a) -> int:
    res = V.validate(a.spec)
    print(V.report(res))
    return 0 if res.ok else 1


def cmd_schema(a) -> int:
    out = HERE / "schema" / "proposal.schema.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(spec_schema(), indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {out}")
    return 0


def cmd_prompt(a) -> int:
    import promptgen

    text = promptgen.build_prompt(HERE / "data" / "customer.json", HERE / "data" / "policy.yaml",
                                  [HERE / "examples" / "pinecrest.yaml", HERE / "examples" / "larkspur.yaml"], TASK)  # fmt: skip
    (HERE / "ai-prompt.txt").write_text(text)
    print(f"wrote {HERE / 'ai-prompt.txt'} ({len(text.split())} words)")
    return 0


def _checked(a):
    res = V.validate(a.spec)
    if not res.ok:
        print(V.report(res), file=sys.stderr)
        raise SystemExit(1)
    for p in res.problems:
        print(f"warning  {p}", file=sys.stderr)
    return res


def cmd_preview(a) -> int:
    import render_html

    res = _checked(a)
    brand = a.brand or res.spec["brand"]
    out = Path(a.out) / brand
    out.mkdir(parents=True, exist_ok=True)
    p = render_html.write(res, brand, out / "proposal.html", Path(a.fonts_dir) if a.fonts_dir else None, a.fallback_fonts)
    print(f"wrote {p}")
    return 0


def cmd_export(a) -> int:
    import export

    res = _checked(a)
    brand = a.brand or res.spec["brand"]
    export.run(res, brand, Path(a.out) / brand, Path(a.fonts_dir) if a.fonts_dir else None, a.fallback_fonts)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("spec")
    v.set_defaults(fn=cmd_validate)
    sub.add_parser("schema").set_defaults(fn=cmd_schema)
    sub.add_parser("prompt").set_defaults(fn=cmd_prompt)
    for name, fn in (("preview", cmd_preview), ("export", cmd_export)):
        p = sub.add_parser(name)
        p.add_argument("spec")
        p.add_argument("--brand", help="brand name (overrides the spec's `brand:`)")
        p.add_argument("--out", default=str(HERE / "out"))
        p.add_argument("--fonts-dir", default=os.environ.get("DECK_FONTS_DIR"), help="folder with <Family>-Regular.ttf and -Bold.ttf (env DECK_FONTS_DIR)")
        p.add_argument("--fallback-fonts", action="store_true", help="write Arial and Courier New instead of the brand fonts")
        p.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
