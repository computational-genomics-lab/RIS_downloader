"""DataCite REST API (https://api.datacite.org): Zenodo, software, datasets and other non-journal DOIs."""
from __future__ import annotations

import re

from ..models import Citation, Person, Record
from ..text import clean_abstract, clean_doi, clean_text, date_from_iso, norm_key, split_display_name
from .base import Provider, quote_doi, version_key

DATACITE_RIS = {
    "software": "COMP", "computationalnotebook": "COMP", "workflow": "COMP", "model": "COMP",
    "dataset": "DATA", "collection": "DATA", "datapaper": "JOUR", "journalarticle": "JOUR", "journal": "JOUR",
    "book": "BOOK", "bookchapter": "CHAP", "conferencepaper": "CONF", "conferenceproceeding": "CONF",
    "report": "RPRT", "standard": "RPRT", "outputmanagementplan": "RPRT", "preprint": "JOUR",
    "dissertation": "THES", "interactiveresource": "ELEC", "service": "ELEC", "text": "GEN",
    "image": "GEN", "audiovisual": "GEN", "event": "GEN", "physicalobject": "GEN", "sound": "GEN",
    "studyregistration": "GEN", "instrument": "GEN", "peerreview": "GEN", "other": "GEN",
}
_ES_SPECIAL = re.compile(r'[+\-=&|><!(){}\[\]^"~*?:\\/]')


def datacite_person(c: dict) -> Person:
    name = clean_text(c.get("name", ""))
    if c.get("nameType") == "Organizational":
        return Person(literal=name)
    family, given = clean_text(c.get("familyName", "")), clean_text(c.get("givenName", ""))
    if family:
        return Person(family=family, given=given)
    if "," in name:
        fam, giv = split_display_name(name)
        return Person(family=fam, given=giv)
    return Person(literal=name)


class DataCiteProvider(Provider):
    name = "datacite"
    BASE = "https://api.datacite.org"

    def lookup_doi(self, doi: str, log: list, action: str = "doi-lookup") -> Record | None:
        status, data = self._get_json(f"{self.BASE}/dois/{quote_doi(doi)}", None, log, action, doi,
                                      bucket="datacite")
        attrs = ((data or {}).get("data") or {}).get("attributes") if isinstance(data, dict) else None
        if not attrs:
            return None
        rec = self.to_record(attrs, "doi")
        self._log(log, action, doi, "found", status, f"{rec.title[:100]} (version {rec.version or '-'})")
        return rec

    def search(self, c: Citation, log: list, rows: int = 5) -> list[Record]:
        title = c.title_core or c.title
        if not title:
            return []
        query = re.sub(r"\s+", " ", _ES_SPECIAL.sub(" ", title)).strip()
        status, data = self._get_json(f"{self.BASE}/dois", {"query": query, "page[size]": rows}, log, "search",
                                      query, bucket="datacite")
        items = (data or {}).get("data") or [] if isinstance(data, dict) else []
        recs = [self.to_record(i.get("attributes") or {}, "title-search") for i in items if i.get("attributes")]
        self._log(log, "search", query, "found" if recs else "no_match", status, f"{len(recs)} candidate(s)")
        return recs

    def find_version(self, concept: Record, version: str, log: list, limit: int = 100) -> Record | None:
        """Find the record for the cited version among a concept DOI's 'HasVersion' relations.

        Zenodo record numbers grow with time and so (almost always) do version numbers, so a binary
        search over the numerically sorted DOIs usually needs ~7 lookups even for projects with 80+
        releases; a bounded linear scan covers the remaining cases. Every lookup is cached.
        """
        target = version_key(version)
        dois = [r["id"] for r in concept.extra.get("relations", [])
                if r.get("type") == "HasVersion" and r.get("idtype") == "DOI"]
        seen: dict[str, Record | None] = {}

        def fetch(doi: str) -> Record | None:
            if doi not in seen:
                seen[doi] = self.lookup_doi(doi, log, action="version-lookup")
            return seen[doi]

        numbered = [(int(m.group(1)), d) for d in dois if (m := re.search(r"(\d+)$", d))]
        if _version_tuple(target) and len(numbered) == len(dois) > 2:
            ordered = [d for _, d in sorted(numbered)]
            lo, hi = 0, len(ordered) - 1
            while lo <= hi and len(seen) < limit and self.available:
                mid = (lo + hi) // 2
                rec = fetch(ordered[mid])
                found = _version_tuple(version_key(rec.version)) if rec else None
                if found is None:
                    break
                if found == _version_tuple(target):
                    return rec
                lo, hi = (mid + 1, hi) if found < _version_tuple(target) else (lo, mid - 1)
        for doi in dois:
            if len(seen) >= limit or not self.available:
                break
            rec = fetch(doi)
            if rec is not None and version_key(rec.version) == target:
                return rec
        return None

    def to_record(self, a: dict, method: str) -> Record:
        titles = a.get("titles") or []
        main = next((t.get("title") for t in titles if not t.get("titleType")), None) or \
            (titles[0].get("title") if titles else "")
        subtitle = next((t.get("title") for t in titles if t.get("titleType") == "Subtitle"), "")
        title = clean_text(main)
        if subtitle and norm_key(subtitle) not in norm_key(title):
            title = f"{title}: {clean_text(subtitle)}"
        types = a.get("types") or {}
        general = (types.get("resourceTypeGeneral") or "").replace(" ", "").lower()
        ris_type = DATACITE_RIS.get(general) or (types.get("ris") or "GEN").upper()
        year = a.get("publicationYear")
        year = int(year) if str(year or "").isdigit() else None
        date, other_years = "", set()
        for d in a.get("dates") or []:
            y, ris_date = date_from_iso(d.get("date", ""))
            if y and d.get("dateType") in ("Issued", "Available", "Accepted", "Copyrighted"):
                other_years.add(y)
                if d.get("dateType") == "Issued" and y == year:
                    date = ris_date
        if year:
            other_years.add(year)
        publisher = a.get("publisher")
        if isinstance(publisher, dict):
            publisher = publisher.get("name", "")
        descriptions = a.get("descriptions") or []
        abstract = next((d.get("description") for d in descriptions if d.get("descriptionType") == "Abstract"),
                        descriptions[0].get("description") if descriptions else "")
        relations = [{"type": r.get("relationType", ""), "id": clean_text(r.get("relatedIdentifier", "")),
                      "idtype": r.get("relatedIdentifierType", "")} for r in (a.get("relatedIdentifiers") or [])]
        doi = clean_doi(a.get("doi", ""))
        rec = Record(
            provider="datacite", method=method, ris_type=ris_type,
            source_type=types.get("resourceTypeGeneral") or types.get("resourceType") or "",
            title=title, authors=[datacite_person(c) for c in a.get("creators") or []],
            editors=[datacite_person(c) for c in a.get("contributors") or [] if c.get("contributorType") == "Editor"],
            year=year, date=date, other_years=sorted(other_years),
            container=clean_text((a.get("container") or {}).get("title", "")),
            publisher=clean_text(publisher), doi=doi, url=f"https://doi.org/{doi}" if doi else "",
            version=clean_text(a.get("version") or ""), abstract=clean_abstract(abstract),
        )
        rec.extra.update({
            "relations": relations, "state": a.get("state", ""), "landing_page": a.get("url", ""),
            "is_concept": any(r["type"] == "HasVersion" for r in relations),
            "concept_doi": next((r["id"] for r in relations if r["type"] == "IsVersionOf"
                                 and r["idtype"] == "DOI"), ""),
            "resource_type": types.get("resourceType", ""),
        })
        github = next((r["id"] for r in relations if "github.com" in r["id"].lower()), "")
        if github:
            rec.extra["github_url"] = github
        return rec


def _version_tuple(v: str) -> tuple | None:
    parts = re.split(r"[.\-]", v or "")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)
