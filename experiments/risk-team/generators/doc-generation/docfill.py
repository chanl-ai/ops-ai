"""Fill a Word template from a JSON record. Prototype: not shipped code.

Template syntax (placeholders may be split across runs, and sit in tables, headers and footers):
  {{ path }}                       a value; path is dotted with [n] for lists: covenants[1].test
  {{ path | money(loan.currency) }}  filters: money, money_words, pct, date
  {% each list as x %} first cell of a table row: the row repeats per item; {{ x.field }}, {{ loop.index }}
  {% if path %} ... {% endif %}    each marker alone in its own paragraph, body level: the span is kept or dropped

Every problem is collected before anything is written, so a person fixes the record once, not once per field."""

from __future__ import annotations

import copy
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from docx.oxml.ns import qn
from docx.text.run import Run

PATH = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[\d+\])*"
TOKEN = re.compile(
    rf"\{{\{{\s*(?P<path>{PATH})\s*(?:\|\s*(?P<f>\w+)\s*(?:\(\s*(?P<arg>{PATH})\s*\))?\s*)?\}}\}}"
    rf"|\{{%\s*each\s+(?P<each>{PATH})\s+as\s+(?P<alias>\w+)\s*%\}}"
)
IF = re.compile(rf"\s*\{{%\s*if\s+(?P<path>{PATH})\s*%\}}\s*")
ENDIF = re.compile(r"\s*\{%\s*endif\s*%\}\s*")
STRAY = re.compile(r"\{\{|\}\}|\{%|%\}")
XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
CURRENCY = {"USD": ("$", "dollar", "dollars", "cent", "cents"), "EUR": ("€", "euro", "euros", "cent", "cents"),
            "GBP": ("£", "pound", "pounds", "penny", "pence")}  # fmt: skip
ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen").split()  # fmt: skip
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


class FillError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def lookup(data: dict, path: str):
    cur = data
    for key, idx in re.findall(r"([A-Za-z_]\w*)|\[(\d+)\]", path):
        if key:
            if not isinstance(cur, dict) or key not in cur:
                raise KeyError(path)
            cur = cur[key]
        else:
            if not isinstance(cur, list) or int(idx) >= len(cur):
                raise KeyError(path)
            cur = cur[int(idx)]
    if cur is None or (isinstance(cur, str) and not cur.strip()):
        raise KeyError(path)  # null and blank are missing: a blank must never print as an empty clause
    return cur


def _dec(v) -> Decimal:
    if isinstance(v, bool):
        raise ValueError("expected an amount, got true/false")
    try:
        d = Decimal(str(v).replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"expected an amount, got {v!r}") from None
    if not d.is_finite():
        raise ValueError(f"expected an amount, got {v!r}")
    if d < 0 or d != d.quantize(Decimal("0.01")) or d >= 10**12:
        raise ValueError(f"amount {d} must be 0 to 999,999,999,999.99 with at most 2 decimals")
    return d


def int_words(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + (f"-{ONES[n % 10]}" if n % 10 else "")
    if n < 1000:
        return f"{ONES[n // 100]} hundred" + (f" {int_words(n % 100)}" if n % 100 else "")
    for size, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            return f"{int_words(n // size)} {name}" + (f" {int_words(n % size)}" if n % size else "")
    raise AssertionError(n)


def money(v, cur: str, words: bool = False) -> str:
    if cur not in CURRENCY:
        raise ValueError(f"currency {cur!r} is not supported (have {', '.join(CURRENCY)})")
    sym, one, many, cone, cmany = CURRENCY[cur]
    d = _dec(v)
    units, cents = int(d), int((d - int(d)) * 100)
    figure = f"{sym}{units:,}" + (f".{cents:02d}" if cents else "")
    if not words:
        return figure
    parts = []
    if units or not cents:
        parts.append(f"{int_words(units)} {one if units == 1 else many}")
    if cents:
        parts.append(f"{int_words(cents)} {cone if cents == 1 else cmany}")
    return f"{figure} ({' and '.join(parts)})"


def apply_filter(name: str | None, v, arg_value):
    if name is None:
        if isinstance(v, (dict, list)):
            raise ValueError("a list or object cannot be printed as text")
        if isinstance(v, bool):
            return "yes" if v else "no"
        out = str(v)
        if XML_BAD.search(out):
            raise ValueError("contains control characters Word cannot store")
        return out
    if name in ("money", "money_words"):
        if arg_value is None:
            raise ValueError(f"{name} needs a currency, e.g. {name}(loan.currency)")
        return money(v, str(arg_value), words=name == "money_words")
    if name == "pct":
        try:
            d = Decimal(str(v))
        except InvalidOperation:
            raise ValueError(f"expected a number, got {v!r}") from None
        if not d.is_finite() or abs(d) > 1000:
            raise ValueError(f"expected a percentage between -1000 and 1000, got {v!r}")
        return f"{d.normalize():f}%"
    if name == "date":
        d = date.fromisoformat(str(v))
        return f"{d:%B} {d.day}, {d.year}"
    raise ValueError(f"unknown filter {name!r}")


class Filler:
    def __init__(self, data: dict) -> None:
        self.data, self.problems = data, []

    def _problem(self, text: str) -> None:
        if text not in self.problems:
            self.problems.append(text)

    def _get(self, local: dict, labels: dict, path: str):
        first = re.match(r"\w+", path).group(0)
        try:
            return lookup(local, path)
        except KeyError:
            shown = labels.get(first, first) + path[len(first):] if first in labels else path
            self._problem(f"missing: {shown}")
            return None

    def _value(self, m: re.Match, local: dict, labels: dict) -> str:
        if m["each"]:
            if not labels:
                self._problem("template: an each marker must start a table row")
            return ""
        v = self._get(local, labels, m["path"])
        arg = self._get(local, labels, m["arg"]) if m["arg"] else None
        if v is None or (m["arg"] and arg is None):
            return ""
        try:
            return apply_filter(m["f"], v, arg)
        except (ValueError, TypeError, ArithmeticError) as e:  # a bad value is a reported problem, never a traceback
            self._problem(f"bad value: {labels.get(m['path'].split('.')[0], m['path'])}: {e}")
            return ""

    def paragraph(self, p, local: dict, labels: dict) -> None:
        # Every run the paragraph owns, wherever it is wrapped (hyperlink, content control, tracked insertion, smart
        # tag); a nested paragraph (text box) owns its own runs.
        runs = [Run(r, None) for r in p.iter(qn("w:r")) if next(r.iterancestors(qn("w:p"))) is p]
        texts = [r.text for r in runs]
        full = "".join(texts)
        if not STRAY.search(full):
            return
        if STRAY.search(TOKEN.sub("", full)):
            self._problem(f"template: broken placeholder near {full[:70]!r}")
            return
        starts = [sum(len(t) for t in texts[:i]) for i in range(len(texts))]
        new = list(texts)
        for m in reversed(list(TOKEN.finditer(full))):
            a, b = m.span()
            i = max(k for k in range(len(texts)) if starts[k] <= a)
            j = max(k for k in range(len(texts)) if starts[k] < b)
            value = self._value(m, local, labels)
            if i == j:
                new[i] = new[i][: a - starts[i]] + value + new[i][b - starts[i] :]
            else:
                new[i] = new[i][: a - starts[i]] + value
                for k in range(i + 1, j):
                    new[k] = ""
                new[j] = new[j][b - starts[j] :]
        for r, old, now in zip(runs, texts, new):
            if old != now:
                r.text = now  # run.text escapes & < > and keeps the run's formatting

    def paragraphs(self, el, local=None, labels=None) -> None:
        for p in list(el.iter(qn("w:p"))):
            self.paragraph(p, local or self.data, labels or {})

    def rows(self, body) -> None:
        for tr in list(body.iter(qn("w:tr"))):
            first = "".join(t.text or "" for t in tr.iter(qn("w:t")))
            m = re.match(rf"\s*\{{%\s*each\s+(?P<path>{PATH})\s+as\s+(?P<alias>\w+)\s*%\}}", first)
            if not m:
                continue
            try:
                items = lookup(self.data, m["path"])
            except KeyError:
                self._problem(f"missing: {m['path']}")
                items = []
            if items != [] and not isinstance(items, list):
                self._problem(f"bad value: {m['path']}: expected a list")
                items = []
            elif items == [] and f"missing: {m['path']}" not in self.problems:
                self._problem(f"missing: {m['path']} (the list is empty, so its table would print with no rows)")
            for i, item in enumerate(items):
                clone = copy.deepcopy(tr)
                tr.addprevious(clone)
                self.paragraphs(clone, {**self.data, m["alias"]: item, "loop": {"index": i + 1}},
                                {m["alias"]: f"{m['path']}[{i}]"})  # fmt: skip
            tr.getparent().remove(tr)

    def sections(self, body) -> None:
        keep = [True]
        for el in list(body):
            text = "".join(t.text or "" for t in el.iter(qn("w:t"))) if el.tag == qn("w:p") else None
            if text is not None and IF.fullmatch(text):
                try:
                    flag = bool(lookup(self.data, IF.fullmatch(text)["path"]))
                except KeyError:
                    self._problem(f"missing: {IF.fullmatch(text)['path']}")
                    flag = False
                keep.append(keep[-1] and flag)
                body.remove(el)
            elif text is not None and ENDIF.fullmatch(text):
                if len(keep) == 1:
                    self._problem("template: {% endif %} without {% if %}")
                else:
                    keep.pop()
                body.remove(el)
            elif not keep[-1] and el.tag != qn("w:sectPr"):
                body.remove(el)
        if len(keep) > 1:
            self._problem("template: {% if %} without {% endif %}")


def fill_document(doc, data: dict) -> None:
    f = Filler(data)
    body = doc.element.body
    f.sections(body)  # drop optional spans first: a dropped clause's placeholders must not be required
    f.rows(body)
    f.paragraphs(body)
    for s in doc.sections:
        for hf in (s.header, s.footer, s.first_page_header, s.first_page_footer, s.even_page_header, s.even_page_footer):
            if not hf.is_linked_to_previous:
                f.paragraphs(hf._element)
    if f.problems:
        raise FillError(f.problems)


def converter_image() -> str | None:
    """The converter image's name when this docker holds it. A docker without the image (a hosted CI runner) is no
    converter: `docker run` would try a pull and exit 125, which `to_pdf` would raise instead of answering None."""
    image = os.environ.get("DOCGEN_CONVERTER_IMAGE", "ops-ai-converter:dev")
    if not shutil.which("docker"):
        return None
    found = subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=30)
    return image if found.returncode == 0 else None


def to_pdf(path: Path) -> Path | None:
    """PDF beside the file: local soffice if present, else the product's converter image (the same LibreOffice
    7.4 documents-service uses), else None."""
    path = Path(path)
    flt = ("pdf:impress_pdf_Export" if path.suffix == ".pptx" else "pdf:writer_pdf_Export")
    common = ["--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard"]
    work = Path(tempfile.mkdtemp(prefix="docgen-"))
    try:
        work.chmod(0o777)  # the image runs as uid 10001
        shutil.copy(path, work / path.name)
        if shutil.which("soffice"):
            cmd = ["soffice", *common, f"-env:UserInstallation=file://{work}/profile", "--convert-to", flt,
                   "--outdir", str(work), str(work / path.name)]  # fmt: skip
        elif image := converter_image():
            cmd = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "soffice", "-v", f"{work}:/work",
                   image, *common, "-env:UserInstallation=file:///tmp/profile", "--convert-to", flt,
                   "--outdir", "/work", f"/work/{path.name}"]  # fmt: skip
        else:
            return None
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
        pdf = work / path.with_suffix(".pdf").name
        if not pdf.is_file():
            return None
        shutil.copy(pdf, path.with_suffix(".pdf"))
        return path.with_suffix(".pdf")
    finally:
        shutil.rmtree(work, ignore_errors=True)
