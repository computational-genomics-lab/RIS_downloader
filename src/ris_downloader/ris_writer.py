"""Serialise records as RIS.

Tag choices follow the RIS specification and were checked against Zotero's RIS import translator
(RIS.js), which stores any tag that has no field for the item type in a "no corresponding Zotero
field" note. Hence a per-type whitelist:

* journal name in T2 (full) and JO (abbreviation, as the RIS spec defines JO); no PB for JOUR
  (Zotero journal articles have no publisher field)
* abstract in AB only (AB and N2 both map to the abstract; writing both duplicates it)
* version in ET for COMP/DATA (Zotero: versionNumber)
* no VL/IS/SP/PB on ELEC (Zotero treats VL on web pages as an access year)
* editors: A2 for chapters/conference papers/articles, A3 for books
* dates: PY = year, DA = YYYY/MM/DD from the same source, Y2 = access date
* UTF-8, CRLF line endings as in the RIS specification
"""
from __future__ import annotations

from .models import Record
from .text import single_line

RIS_TYPES = {"JOUR", "BOOK", "CHAP", "CONF", "RPRT", "ELEC", "COMP", "DATA", "THES", "GEN"}

ALLOWED_TAGS = {
    "JOUR": {"TY", "AU", "A2", "TI", "T2", "T3", "JO", "PY", "DA", "VL", "IS", "SP", "EP", "SN", "DO", "UR",
             "Y2", "AB", "N1", "ER"},
    "CHAP": {"TY", "AU", "A2", "A3", "TI", "T2", "T3", "SV", "PY", "DA", "VL", "SP", "EP", "ET", "PB", "CY",
             "SN", "DO", "UR", "Y2", "AB", "N1", "ER"},
    "BOOK": {"TY", "AU", "A2", "A3", "TI", "T2", "PY", "DA", "VL", "ET", "PB", "CY", "SN", "DO", "UR", "Y2",
             "AB", "N1", "ER"},
    "CONF": {"TY", "AU", "A2", "TI", "T2", "C3", "T3", "C1", "PY", "DA", "VL", "SP", "EP", "PB", "SN", "DO",
             "UR", "Y2", "AB", "N1", "ER"},
    "RPRT": {"TY", "AU", "A2", "TI", "T2", "M3", "SN", "PB", "CY", "PY", "DA", "SP", "EP", "DO", "UR", "Y2",
             "AB", "N1", "ER"},
    "ELEC": {"TY", "AU", "TI", "T2", "M3", "PY", "DA", "DO", "UR", "Y2", "AB", "N1", "ER"},
    "COMP": {"TY", "AU", "TI", "T2", "ET", "PB", "CY", "PY", "DA", "DO", "UR", "Y2", "AB", "N1", "ER"},
    "DATA": {"TY", "AU", "TI", "ET", "PB", "CY", "PY", "DA", "DO", "UR", "Y2", "AB", "N1", "ER"},
    "THES": {"TY", "AU", "TI", "M3", "PB", "CY", "PY", "DA", "DO", "UR", "Y2", "AB", "N1", "ER"},
    "GEN": {"TY", "AU", "A2", "TI", "T2", "JO", "PY", "DA", "VL", "IS", "SP", "EP", "SN", "DO", "UR", "Y2", "AB",
            "N1", "ER"},
}
EDITOR_TAG = {"CHAP": "A2", "CONF": "A2", "JOUR": "A2", "GEN": "A2", "BOOK": "A3"}


def record_fields(rec: Record, *, notes: list[str] | None = None, include_abstract: bool = True) -> list[tuple[str, str]]:
    ty = rec.ris_type if rec.ris_type in RIS_TYPES else "GEN"
    allowed = ALLOWED_TAGS[ty]
    out: list[tuple[str, str]] = [("TY", ty)]

    def add(tag: str, value) -> None:
        value = single_line(value)
        if value and tag in allowed:
            out.append((tag, value))

    for person in rec.authors:
        add("AU", person.ris())
    editor_tag = EDITOR_TAG.get(ty)
    if editor_tag:
        for person in rec.editors:
            add(editor_tag, person.ris())
    add("TI", rec.title)
    if ty == "CONF":
        add("T2", rec.conference or rec.container)
        if rec.conference and rec.container:
            add("C3", rec.container)
    elif ty in ("JOUR", "CHAP", "ELEC", "GEN"):
        add("T2", rec.container)
    elif ty in ("BOOK", "RPRT", "COMP") and rec.series:
        add("T2", rec.series)
    if ty in ("CHAP", "CONF") and rec.series:
        add("T3", rec.series)
    if ty == "CHAP":
        add("SV", rec.series_volume)
    if ty in ("JOUR", "GEN"):
        add("JO", rec.container_abbrev)
    if rec.year:
        add("PY", f"{rec.year:04d}")
        if rec.date and rec.date.startswith(f"{rec.year:04d}/"):
            add("DA", rec.date)
    add("VL", rec.volume)
    add("IS", rec.issue)
    if rec.first_page:
        add("SP", rec.first_page)
        if rec.last_page and rec.last_page != rec.first_page:
            add("EP", rec.last_page)
    elif rec.article_number:
        add("SP", rec.article_number)
    add("ET", rec.version)
    add("M3", rec.report_type)
    add("PB", rec.publisher)
    add("C1" if ty == "CONF" else "CY", rec.place)
    if ty in ("JOUR", "GEN"):
        add("SN", ", ".join(dict.fromkeys(rec.issn)))
    elif ty in ("BOOK", "CHAP", "CONF"):
        add("SN", ", ".join(dict.fromkeys(rec.isbn)))
    add("DO", rec.doi)
    add("UR", rec.url)
    add("Y2", rec.access_date)
    if include_abstract:
        add("AB", rec.abstract)
    for note in notes or []:
        add("N1", note)
    out.append(("ER", ""))
    return out


def format_ris(fields: list[tuple[str, str]], newline: str = "\r\n") -> str:
    lines = [f"{tag}  - {value}" if tag != "ER" else "ER  - " for tag, value in fields]
    return newline.join(lines) + newline


def write_ris(path, text: str, *, bom: bool = False) -> None:
    data = text.encode("utf-8")
    if bom:
        data = b"\xef\xbb\xbf" + data
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
