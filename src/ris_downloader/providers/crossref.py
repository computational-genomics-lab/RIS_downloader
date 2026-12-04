"""Crossref REST API (https://api.crossref.org): DOI lookup and bibliographic search."""
from __future__ import annotations

from ..models import Citation, Person, Record
from ..text import clean_abstract, clean_doi, clean_text, date_from_parts, norm_key, split_pages
from .base import Provider, first, quote_doi, search_query

CROSSREF_RIS = {
    "journal-article": "JOUR", "proceedings-article": "CONF", "book-chapter": "CHAP", "book-section": "CHAP",
    "book-part": "CHAP", "reference-entry": "CHAP", "book": "BOOK", "edited-book": "BOOK", "monograph": "BOOK",
    "reference-book": "BOOK", "book-set": "BOOK", "book-series": "BOOK", "book-track": "CHAP",
    "proceedings": "BOOK", "report": "RPRT", "report-component": "RPRT", "report-series": "RPRT",
    "standard": "RPRT", "dataset": "DATA", "database": "DATA", "dissertation": "THES",
    "posted-content": "JOUR", "journal-issue": "JOUR", "peer-review": "GEN", "component": "GEN",
    "grant": "GEN", "other": "GEN",
}
SEARCH_FIELDS = ("DOI,title,subtitle,author,editor,issued,published-print,published-online,published,posted,"
                 "journal-issue,container-title,short-container-title,volume,issue,page,article-number,type,"
                 "subtype,publisher,publisher-location,ISSN,ISBN,event,institution,group-title,URL,score")


def crossref_person(a: dict) -> Person:
    if a.get("family"):
        return Person(family=clean_text(a["family"]), given=clean_text(a.get("given", "")))
    return Person(literal=clean_text(a.get("name") or a.get("given") or ""))


class CrossrefProvider(Provider):
    name = "crossref"
    BASE = "https://api.crossref.org"

    def __init__(self, client, settings=None, email: str = ""):
        super().__init__(client, settings)
        self.params = {"mailto": email} if email else {}

    def lookup_doi(self, doi: str, log: list) -> Record | None:
        status, data = self._get_json(f"{self.BASE}/works/{quote_doi(doi)}", self.params, log, "doi-lookup", doi,
                                      bucket="crossref-lookup")
        msg = (data or {}).get("message") if isinstance(data, dict) else None
        if not msg:
            return None
        rec = self.to_record(msg, "doi")
        self._log(log, "doi-lookup", doi, "found", status, rec.title[:120])
        return rec

    def search(self, c: Citation, log: list, rows: int = 5) -> list[Record]:
        query = search_query(c)
        if not query:
            return []
        params = {"query.bibliographic": query, "rows": rows, "select": SEARCH_FIELDS, **self.params}
        status, data = self._get_json(f"{self.BASE}/works", params, log, "search", query, bucket="crossref-search")
        if not isinstance(data, dict):
            return []
        items = (data.get("message") or {}).get("items") or []
        recs = [self.to_record(i, "title-search") for i in items]
        self._log(log, "search", query, "found" if recs else "no_match", status, f"{len(recs)} candidate(s)")
        return recs

    def to_record(self, m: dict, method: str) -> Record:
        ctype = m.get("type", "")
        title = clean_text(first(m.get("title")))
        subtitle = clean_text(first(m.get("subtitle")))
        if subtitle and norm_key(subtitle) not in norm_key(title):
            title = f"{title}: {subtitle}" if title else subtitle

        issue_print = (m.get("journal-issue") or {}).get("published-print")
        variants = [m.get("published-print"), issue_print, m.get("issued"), m.get("published-online"),
                    m.get("posted"), m.get("published")]
        preferred = next((v for v in (m.get("published-print"), issue_print, m.get("issued"),
                                      m.get("published-online"), m.get("posted")) if v and v.get("date-parts")), None)
        year, date = date_from_parts(preferred.get("date-parts")) if preferred else (None, "")
        other_years = sorted({y for y in (date_from_parts((v or {}).get("date-parts"))[0] for v in variants) if y})

        containers = [clean_text(x) for x in (m.get("container-title") or []) if x]
        first_page, last_page = split_pages(m.get("page", ""))
        doi = clean_doi(m.get("DOI", ""))
        rec = Record(
            provider="crossref", method=method, ris_type=CROSSREF_RIS.get(ctype, "GEN"), source_type=ctype,
            title=title, authors=[crossref_person(a) for a in m.get("author", [])],
            editors=[crossref_person(a) for a in m.get("editor", [])],
            year=year, date=date, other_years=other_years,
            container=containers[-1] if containers else "",
            container_abbrev=clean_text(first(m.get("short-container-title"))),
            volume=clean_text(m.get("volume", "")), issue=clean_text(m.get("issue", "")),
            first_page=first_page, last_page=last_page, article_number=clean_text(m.get("article-number", "")),
            publisher=clean_text(m.get("publisher", "")), place=clean_text(m.get("publisher-location", "")),
            doi=doi, url=f"https://doi.org/{doi}" if doi else clean_text(m.get("URL", "")),
            issn=[clean_text(x) for x in m.get("ISSN", [])], isbn=[clean_text(x) for x in m.get("ISBN", [])],
            abstract=clean_abstract(m.get("abstract", "")),
        )
        if ctype in ("journal-article", "journal-issue") and containers:
            rec.container = containers[0]
        if len(containers) > 1 and rec.ris_type in ("CHAP", "CONF", "BOOK"):
            rec.extra["container_titles"] = containers
            rec.series = containers[0]
        if ctype == "posted-content":
            inst = first(m.get("institution"), {}) or {}
            rec.container = rec.container or clean_text(inst.get("name", "") if isinstance(inst, dict) else "")
            rec.extra["subtype"] = m.get("subtype", "")
        event = m.get("event") or {}
        if event.get("name"):
            rec.conference = clean_text(event["name"])
        updates = [u for u in (m.get("updated-by") or []) if isinstance(u, dict)]
        if updates:
            rec.extra["updated_by"] = [{"type": u.get("type", ""), "doi": u.get("DOI", "")} for u in updates]
        if m.get("score") is not None:
            rec.extra["provider_score"] = m.get("score")
        return rec
