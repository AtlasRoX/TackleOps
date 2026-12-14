# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Pre-flight GDPR PII scrubber for task inputs, run before text leaves for an external API.

Deterministic: regexes plus a few fixed heuristics, no model and no randomness, so the same
input always yields the same output and the same counts.

    emails                    -> [REDACTED_EMAIL]
    phone numbers             -> [REDACTED_PHONE]
    person-name columns       -> [REDACTED_NAME]   (CSV headers and Markdown table headers
                                                     named customer_name, full_name, contact)

A phone number is a run of 7-15 digits that either starts with `+`, carries a parenthesised
area code, or has at least three digit groups split by one consistent separator; dates and
thousands-grouped figures are never phones.
This keeps figures such as `1234567`, `12.50` or `2024-01-15` in a business spreadsheet intact.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

REDACTED_EMAIL = "[REDACTED_EMAIL]"
REDACTED_PHONE = "[REDACTED_PHONE]"
REDACTED_NAME = "[REDACTED_NAME]"

NAME_COLUMNS = frozenset({"customer_name", "full_name", "contact"})
SCRUB_SUFFIXES = frozenset({".csv", ".tsv", ".md", ".markdown", ".txt"})

_EMAIL = re.compile(
    r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)
_PHONE = re.compile(
    r"(?<![\w+])"
    r"(?:\+\d{1,3}[ .-]?)?"
    r"(?:\(\d{1,4}\)[ .-]?)?"
    r"\d{1,8}(?:[ .-]\d{1,8}){1,5}"
    r"(?![\w])"
    r"|(?<![\w+])\+\d{7,15}(?!\w)"
)
_DATE = re.compile(r"^\d{4}[-./]\d{1,2}[-./]\d{1,2}$|^\d{1,2}[-./]\d{1,2}[-./]\d{2,4}$")
_MD_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


@dataclass
class PIIResult:
    """Scrubbed text plus per-kind redaction counts."""

    text: str
    counts: dict[str, int] = field(default_factory=lambda: {"email": 0, "phone": 0, "name": 0})

    @property
    def pii_redaction_count(self) -> int:
        return sum(self.counts.values())

    def summary(self) -> dict:
        return {"pii_redaction_count": self.pii_redaction_count, "by_kind": dict(self.counts)}


def _norm_header(cell: str) -> str:
    return re.sub(r"[\s-]+", "_", cell.strip().strip("*_`").strip().lower())


def _is_phone(match: str) -> bool:
    digits = sum(c.isdigit() for c in match)
    if not 7 <= digits <= 15 or _DATE.match(match.strip()):
        return False
    if match.lstrip().startswith("+") or "(" in match:
        return True
    groups = re.findall(r"\d+", match)
    if len(groups) < 3 or len(set(re.findall(r"[ .-]", match))) != 1:
        return False
    # 1.234.567 / 12 345 678: a thousands-grouped figure, not a phone number.
    return not (len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:]))


def _scrub_free_text(text: str, counts: dict[str, int]) -> str:
    def email(_m: re.Match) -> str:
        counts["email"] += 1
        return REDACTED_EMAIL

    def phone(m: re.Match) -> str:
        if not _is_phone(m.group(0)):
            return m.group(0)
        counts["phone"] += 1
        return REDACTED_PHONE

    return _PHONE.sub(phone, _EMAIL.sub(email, text))


def _scrub_delimited(text: str, delimiter: str, counts: dict[str, int]) -> str:
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    if not rows:
        return text
    name_idx = {i for i, h in enumerate(rows[0]) if _norm_header(h) in NAME_COLUMNS}
    newline = "\r\n" if "\r\n" in text else "\n"
    out = io.StringIO()
    writer = csv.writer(out, delimiter=delimiter, lineterminator=newline)
    writer.writerow(rows[0])
    for row in rows[1:]:
        new = []
        for i, cell in enumerate(row):
            if i in name_idx and cell.strip():
                counts["name"] += 1
                new.append(REDACTED_NAME)
            else:
                new.append(_scrub_free_text(cell, counts))
        writer.writerow(new)
    body = out.getvalue()
    return body if text.endswith(("\n", "\r")) else body.rstrip("\r\n")


def _split_md_row(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return inner.split("|")


def _scrub_markdown(text: str, counts: dict[str, int]) -> str:
    lines = text.splitlines(keepends=True)
    name_idx: set[int] = set()
    in_table = False
    for n, line in enumerate(lines):
        stripped = line.strip()
        if n + 1 < len(lines) and "|" in stripped and _MD_SEPARATOR.match(lines[n + 1]):
            name_idx = {
                i for i, h in enumerate(_split_md_row(stripped)) if _norm_header(h) in NAME_COLUMNS
            }
            in_table = False
            continue
        if _MD_SEPARATOR.match(stripped) and "-" in stripped:
            in_table = True
            continue
        if in_table and stripped.startswith("|") and name_idx:
            cells = _split_md_row(stripped)
            for i in name_idx:
                if i < len(cells) and cells[i].strip():
                    counts["name"] += 1
                    cells[i] = f" {REDACTED_NAME} "
            eol = line[len(line.rstrip("\r\n")) :]
            lead = line[: len(line) - len(line.lstrip())]
            lines[n] = f"{lead}|{'|'.join(cells)}|{eol}"
        elif not stripped.startswith("|"):
            in_table = False
            name_idx = set()
    return _scrub_free_text("".join(lines), counts)


def scrub_text(text: str, *, kind: str = "text") -> PIIResult:
    """Scrub one document. `kind` is "csv", "tsv", "markdown" or "text" (emails/phones only)."""
    res = PIIResult(text=text)
    if kind == "csv":
        res.text = _scrub_delimited(text, ",", res.counts)
    elif kind == "tsv":
        res.text = _scrub_delimited(text, "\t", res.counts)
    elif kind == "markdown":
        res.text = _scrub_markdown(text, res.counts)
    else:
        res.text = _scrub_free_text(text, res.counts)
    return res


def kind_for(path: Path | str) -> str:
    return {".csv": "csv", ".tsv": "tsv", ".md": "markdown", ".markdown": "markdown"}.get(
        Path(path).suffix.lower(), "text"
    )


def scrub_file(path: Path | str) -> PIIResult:
    """Scrub a CSV/TSV/Markdown/text file in place; returns the result (text is the new body)."""
    p = Path(path)
    raw = p.read_text(encoding="utf-8", errors="replace")
    res = scrub_text(raw, kind=kind_for(p))
    if res.text != raw:
        p.write_text(res.text, encoding="utf-8", newline="")
    return res


def scrub_tree(root: Path | str) -> dict:
    """Scrub every text-like task input under `root` in place.

    Returns {"pii_redaction_count": int, "by_kind": {...}, "files": {rel: count}}.
    """
    root = Path(root)
    total = {"email": 0, "phone": 0, "name": 0}
    files: dict[str, int] = {}
    if root.is_file():
        paths = [root]
        root = root.parent
    else:
        paths = sorted(p for p in root.rglob("*") if p.is_file()) if root.is_dir() else []
    for p in paths:
        if p.suffix.lower() not in SCRUB_SUFFIXES:
            continue
        res = scrub_file(p)
        for k, v in res.counts.items():
            total[k] += v
        if res.pii_redaction_count:
            files[p.relative_to(root).as_posix()] = res.pii_redaction_count
    return {"pii_redaction_count": sum(total.values()), "by_kind": total, "files": files}


__all__ = [
    "NAME_COLUMNS",
    "PIIResult",
    "REDACTED_EMAIL",
    "REDACTED_NAME",
    "REDACTED_PHONE",
    "scrub_file",
    "scrub_text",
    "scrub_tree",
]
