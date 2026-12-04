"""Parse generated RIS back and check it against the record it was written from."""
from __future__ import annotations

import re

from .models import Record
from .ris_writer import ALLOWED_TAGS, RIS_TYPES
from .text import clean_doi, single_line

_LINE_RE = re.compile(r"^([A-Z][A-Z0-9])  - (.*)$")
_DATE_RE = re.compile(r"^\d{4}(?:/\d{2}(?:/\d{2})?)?$")
_SINGLE = ("TY", "TI", "T2", "JO", "PY", "DA", "VL", "IS", "SP", "EP", "DO", "UR", "Y2", "ET", "PB", "AB")


def parse_ris(text: str) -> list[list[tuple[str, str]]]:
    """Minimal strict RIS reader: returns records as lists of (tag, value)."""
    records, current = [], None
    for raw in text.lstrip("﻿").splitlines():
        if not raw.strip():
            continue
        if raw.rstrip() == "ER  -":
            raw = "ER  - "
        m = _LINE_RE.match(raw)
        if not m:
            raise ValueError(f"malformed RIS line: {raw!r}")
        tag, value = m.group(1), m.group(2)
        if tag == "TY":
            if current is not None:
                raise ValueError("TY before ER of the previous record")
            current = [(tag, value)]
        elif tag == "ER":
            if current is None:
                raise ValueError("ER without TY")
            current.append((tag, ""))
            records.append(current)
            current = None
        else:
            if current is None:
                raise ValueError(f"tag {tag} outside a record")
            current.append((tag, value))
    if current is not None:
        raise ValueError("record not terminated by ER")
    return records


def validate_ris(text: str, expected: Record | None = None) -> list[str]:
    """Return a list of problems (empty when the file is valid and consistent)."""
    errors: list[str] = []
    if "\r\n" not in text and "\n" in text:
        errors.append("line endings are not CRLF")
    if any(ord(ch) < 32 and ch not in "\r\n" for ch in text):
        errors.append("control characters in RIS text")
    try:
        records = parse_ris(text)
    except ValueError as exc:
        return [str(exc)]
    if len(records) != 1:
        return errors + [f"expected one record, found {len(records)}"]
    rec = records[0]
    ty = rec[0][1]
    if ty not in RIS_TYPES:
        errors.append(f"unknown RIS type {ty}")
        return errors
    tags = [t for t, _ in rec]
    for tag in tags:
        if tag not in ALLOWED_TAGS[ty]:
            errors.append(f"tag {tag} not allowed for {ty}")
    for tag in _SINGLE:
        if tags.count(tag) > 1:
            errors.append(f"tag {tag} occurs {tags.count(tag)} times")
    values = {}
    for t, v in rec:
        values.setdefault(t, v)
        if t != "ER" and not v.strip():
            errors.append(f"empty {t} value")
    if "TI" not in values:
        errors.append("no title (TI)")
    if "PY" in values and not re.fullmatch(r"\d{4}", values["PY"]):
        errors.append(f"PY is not a 4-digit year: {values['PY']!r}")
    for t in ("DA", "Y2"):
        if t in values and not _DATE_RE.match(values[t]):
            errors.append(f"{t} is not YYYY/MM/DD: {values[t]!r}")
    if "DA" in values and "PY" in values and not values["DA"].startswith(values["PY"]):
        errors.append("DA and PY disagree")
    if "DO" in values and clean_doi(values["DO"]) != values["DO"]:
        errors.append(f"DO is not a bare DOI: {values['DO']!r}")
    if "UR" in values and not values["UR"].lower().startswith(("http://", "https://")):
        errors.append(f"UR is not an http(s) URL: {values['UR']!r}")
    if "EP" in values and "SP" not in values:
        errors.append("EP without SP")
    if expected is not None:
        if single_line(expected.title) and values.get("TI") != single_line(expected.title):
            errors.append("TI differs from the record title")
        if tags.count("AU") != len([a for a in expected.authors if a.ris().strip()]):
            errors.append(f"AU count {tags.count('AU')} differs from {len(expected.authors)} authors")
        if expected.doi and values.get("DO") != single_line(expected.doi):
            errors.append("DO differs from the record DOI")
        if expected.year and values.get("PY") != f"{expected.year:04d}":
            errors.append("PY differs from the record year")
        if expected.url and values.get("UR") != single_line(expected.url):
            errors.append("UR differs from the record URL")
    return errors
