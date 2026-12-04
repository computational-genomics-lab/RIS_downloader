"""OpenAlex API (https://api.openalex.org). Since Feb 2026 OpenAlex expects a (free) API key."""
from __future__ import annotations

import os

from ..models import Citation, Record
from ..text import clean_abstract, clean_doi, clean_text, date_from_iso
from .base import Provider, person_from_name, quote_doi, search_query

OPENALEX_RIS = {
    "article": "JOUR", "review": "JOUR", "letter": "JOUR", "editorial": "JOUR", "erratum": "JOUR",
    "preprint": "JOUR", "book-chapter": "CHAP", "book": "BOOK", "dataset": "DATA", "dissertation": "THES",
    "report": "RPRT", "standard": "RPRT", "software": "COMP", "libguides": "ELEC", "paratext": "GEN",
    "peer-review": "GEN", "supplementary-materials": "DATA", "other": "GEN", "retraction": "JOUR",
}
KEY_HINT = "; OpenAlex needs a free API key: set providers.openalex_api_key in config.yaml or OPENALEX_API_KEY"


def abstract_from_index(index: dict | None) -> str:
    if not index:
        return ""
    words: dict[int, str] = {}
    for word, positions in index.items():
        for p in positions:
            words[p] = word
    return clean_abstract(" ".join(words[i] for i in sorted(words)))


class OpenAlexProvider(Provider):
    name = "openalex"
    BASE = "https://api.openalex.org"

    def __init__(self, client, settings=None, email: str = "", api_key: str = ""):
        super().__init__(client, settings)
        key = api_key or os.environ.get("OPENALEX_API_KEY", "")
        self.params = {k: v for k, v in (("api_key", key), ("mailto", email)) if v}
        if not key and (settings or {}).get("openalex_require_key", True):
            client.disable(self.name, "no API key configured" + KEY_HINT)

    def lookup_doi(self, doi: str, log: list) -> Record | None:
        status, data = self._get_json(f"{self.BASE}/works/doi:{quote_doi(doi)}", self.params, log, "doi-lookup",
                                      doi, bucket="openalex", auth_hint=KEY_HINT)
        if not isinstance(data, dict) or not data.get("id"):
            return None
        rec = self.to_record(data, "doi")
        self._log(log, "doi-lookup", doi, "found", status, rec.title[:120])
        return rec

    def search(self, c: Citation, log: list, rows: int = 5) -> list[Record]:
        query = search_query(c)
        if not query:
            return []
        params = {"search": query, "per_page": rows, **self.params}
        status, data = self._get_json(f"{self.BASE}/works", params, log, "search", query, bucket="openalex",
                                      auth_hint=KEY_HINT)
        items = (data or {}).get("results") or [] if isinstance(data, dict) else []
        recs = [self.to_record(w, "title-search") for w in items]
        self._log(log, "search", query, "found" if recs else "no_match", status, f"{len(recs)} candidate(s)")
        return recs

    def to_record(self, w: dict, method: str) -> Record:
        loc = w.get("primary_location") or {}
        source = loc.get("source") or {}
        biblio = w.get("biblio") or {}
        wtype = w.get("type") or ""
        ris_type = OPENALEX_RIS.get(wtype, "GEN")
        if wtype == "article" and source.get("type") == "conference":
            ris_type = "CONF"
        year = w.get("publication_year")
        _, date = date_from_iso(w.get("publication_date", ""))
        authors = []
        for au in w.get("authorships") or []:
            name = (au.get("author") or {}).get("display_name") or au.get("raw_author_name") or ""
            if name:
                authors.append(person_from_name(name))
        ids = w.get("ids") or {}
        doi = clean_doi(w.get("doi") or ids.get("doi") or "")
        rec = Record(
            provider="openalex", method=method, ris_type=ris_type, source_type=wtype,
            title=clean_text(w.get("title") or w.get("display_name") or ""), authors=authors,
            year=int(year) if year else None, date=date if year and date.startswith(str(year)) else "",
            other_years=[int(year)] if year else [],
            container=clean_text(source.get("display_name", "")),
            publisher=clean_text(source.get("host_organization_name", "")),
            volume=clean_text(biblio.get("volume") or ""), issue=clean_text(biblio.get("issue") or ""),
            first_page=clean_text(biblio.get("first_page") or ""), last_page=clean_text(biblio.get("last_page") or ""),
            doi=doi, url=f"https://doi.org/{doi}" if doi else clean_text(loc.get("landing_page_url") or ""),
            issn=[x for x in (source.get("issn") or []) if x],
            abstract=abstract_from_index(w.get("abstract_inverted_index")),
        )
        rec.identifiers = {k: str(v).rsplit("/", 1)[-1] for k, v in ids.items() if k in ("openalex", "pmid", "pmcid") and v}
        rec.extra["source_type"] = source.get("type", "")
        rec.field_sources["authors"] = "openalex display names (family/given split heuristically)"
        return rec
