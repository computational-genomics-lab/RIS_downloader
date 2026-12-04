"""Europe PMC REST API: biomedical / life-science literature (PubMed, PMC, preprints)."""
from __future__ import annotations

import re

from ..models import Citation, Person, Record
from ..text import clean_abstract, clean_doi, clean_text, date_from_iso, doi_key, initials_to_given, split_pages
from .base import Provider

EPMC_PREPRINT_SOURCES = {"PPR"}


def epmc_person(a: dict) -> Person:
    if a.get("collectiveName"):
        return Person(literal=clean_text(a["collectiveName"]))
    family = clean_text(a.get("lastName", ""))
    given = clean_text(a.get("firstName", "")) or initials_to_given(a.get("initials", ""))
    if family:
        return Person(family=family, given=given)
    return Person(literal=clean_text(a.get("fullName", "")))


class EuropePMCProvider(Provider):
    name = "europepmc"
    BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

    def _query(self, query: str, log: list, action: str, rows: int):
        params = {"query": query, "format": "json", "resultType": "core", "pageSize": rows}
        status, data = self._get_json(self.BASE, params, log, action, query, bucket="europepmc")
        if not isinstance(data, dict):
            return status, []
        return status, ((data.get("resultList") or {}).get("result") or [])

    def lookup_doi(self, doi: str, log: list) -> Record | None:
        status, results = self._query(f'DOI:"{doi}"', log, "doi-lookup", 3)
        match = next((r for r in results if doi_key(r.get("doi", "")) == doi_key(doi)), None)
        if match is None:
            if status == 200:
                self._log(log, "doi-lookup", doi, "not_found", status, "no record with this DOI")
            return None
        rec = self.to_record(match, "doi")
        self._log(log, "doi-lookup", doi, "found", status, rec.title[:120])
        return rec

    def search(self, c: Citation, log: list, rows: int = 5) -> list[Record]:
        title = re.sub(r'["\[\]]', " ", c.title_core or c.title).strip()
        if len(title) < 8:
            return []
        status, results = self._query(f'TITLE:"{title}"', log, "search", rows)
        recs = [self.to_record(r, "title-search") for r in results]
        self._log(log, "search", title, "found" if recs else "no_match", status, f"{len(recs)} candidate(s)")
        return recs

    def to_record(self, r: dict, method: str) -> Record:
        info = r.get("journalInfo") or {}
        journal = info.get("journal") or {}
        first_page, last_page = split_pages(r.get("pageInfo", ""))
        year = info.get("yearOfPublication") or r.get("pubYear")
        year = int(year) if str(year or "").isdigit() else None
        _, print_date = date_from_iso(info.get("printPublicationDate", ""))
        other = {year} if year else set()
        for key in ("firstPublicationDate", "electronicPublicationDate"):
            y, _ = date_from_iso(r.get(key, ""))
            if y:
                other.add(y)
        pub_types = [p.lower() for p in ((r.get("pubTypeList") or {}).get("pubType") or [])]
        source = r.get("source", "")
        ris_type = "JOUR"
        if source in ("NBK", "HIR") or "book" in " ".join(pub_types):
            ris_type = "BOOK"
        rec = Record(
            provider="europepmc", method=method, ris_type=ris_type,
            source_type=f"{source}:{'preprint' if source in EPMC_PREPRINT_SOURCES else ','.join(pub_types[:2])}",
            title=clean_text(r.get("title", "")).rstrip("."),
            authors=[epmc_person(a) for a in ((r.get("authorList") or {}).get("author") or [])],
            year=year, date=print_date if year and print_date.startswith(str(year)) else "",
            other_years=sorted(other),
            container=clean_text(journal.get("title", "") or r.get("journalTitle", "")),
            container_abbrev=clean_text(journal.get("isoabbreviation", "") or journal.get("medlineAbbreviation", "")),
            volume=clean_text(info.get("volume", "") or r.get("journalVolume", "")),
            issue=clean_text(info.get("issue", "") or r.get("issue", "")),
            first_page=first_page, last_page=last_page, doi=clean_doi(r.get("doi", "")),
            abstract=clean_abstract(r.get("abstractText", "")),
            issn=[x for x in (journal.get("issn"), journal.get("essn")) if x],
        )
        rec.url = f"https://doi.org/{rec.doi}" if rec.doi else ""
        rec.identifiers = {k: str(r[k]) for k in ("pmid", "pmcid") if r.get(k)}
        if source in EPMC_PREPRINT_SOURCES:
            rec.extra["preprint"] = True
        return rec
