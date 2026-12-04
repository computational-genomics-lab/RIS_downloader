"""Build the record that is written to RIS from the chosen candidate and the citation.

Policy
------
* Registry records (Crossref, DataCite, Europe PMC, OpenAlex) are authoritative for bibliographic
  fields. Fields the registry lacks may be filled from the citation; every such field is recorded
  in ``field_sources``. The cited DOI and URL are kept exactly as written.
* GitHub and web-page records only confirm that the resource exists and supply facts the citation
  lacks (release date, version tag, page title, site name). The citation's own title, authors and
  dates are kept, because repository/page metadata is not a bibliographic description.
* Concept DOIs (Zenodo "all versions" records) describe the latest release, so the cited version,
  year and title are kept and the mismatch is reported.
"""
from __future__ import annotations

import copy
import re

from .matching import _AUTO_RELEASE_TITLE, _VERSION_TOKEN, abbrev_match
from .models import Citation, Record
from .parsing import citation_to_record
from .providers.base import version_key
from .text import doi_key, norm_key

REGISTRY_PROVIDERS = ("crossref", "datacite", "europepmc", "openalex")


def _fill(rec: Record, attr: str, value, source: str = "citation") -> bool:
    if value and not getattr(rec, attr):
        setattr(rec, attr, value)
        rec.field_sources[attr] = source
        return True
    return False


def merge_registry(c: Citation, chosen: Record, secondary: list[Record]) -> tuple[Record, bool]:
    """Return (final record, whether any field came from the citation)."""
    rec = copy.deepcopy(chosen)
    rec.field_sources = {k: v for k, v in rec.field_sources.items() if v}
    filled = False

    # identifiers exactly as cited
    concept = rec.extra.get("cited_concept_doi")
    if c.doi and (doi_key(c.doi) == doi_key(rec.doi) or (concept and doi_key(concept) == doi_key(c.doi))):
        if concept:
            rec.extra["version_doi"] = rec.doi
        rec.doi = c.doi
    if c.urls:
        rec.url = c.urls[0]
    rec.access_date = c.access_date

    # software / data: keep the cited version and a title that does not name another version
    if rec.ris_type in ("COMP", "DATA") or c.kind in ("software", "dataset"):
        other_version = c.version and any(version_key(t) != version_key(c.version)
                                           for t in _VERSION_TOKEN.findall(rec.title))
        if c.title and (_AUTO_RELEASE_TITLE.match(rec.title or "") or other_version):
            rec.extra["registry_title"] = rec.title
            rec.title = c.title
            rec.field_sources["title"] = "citation (registry title is a release label)"
            filled = True
        if c.version and (not rec.version or (rec.extra.get("is_concept")
                                              and version_key(rec.version) != version_key(c.version))):
            rec.extra["registry_version"] = rec.version
            rec.version = c.version
            rec.field_sources["version"] = "citation"
            filled = True
            if rec.extra.get("is_concept") and c.year and rec.year != c.year:
                rec.extra["registry_year"] = rec.year
                rec.year, rec.date = c.year, ""
                rec.field_sources["year"] = "citation (concept DOI describes a later version)"

    # book chapters: separate book title and series when the registry gives both
    titles = rec.extra.get("container_titles") or []
    if rec.ris_type in ("CHAP", "CONF") and len(titles) > 1:
        if c.book_title:
            book = max(titles, key=lambda t: _sim(t, c.book_title))
        else:
            book = titles[-1]
        rec.container = book
        rest = [t for t in titles if t != book]
        rec.series = rest[0] if rest else rec.series
        if rec.volume and (c.series_volume == rec.volume or (not c.volume and c.series)):
            rec.series_volume, rec.volume = rec.volume, ""
    if rec.ris_type == "CHAP" and not rec.editors and c.editors:
        rec.editors = list(c.editors)
        rec.field_sources["editors"] = "citation"
        filled = True

    # journal abbreviation: registry first, then Europe PMC, then the cited abbreviation if it fits
    if rec.ris_type == "JOUR" and not rec.container_abbrev:
        abbrev = next((s.container_abbrev for s in secondary if s.container_abbrev), "")
        if abbrev:
            rec.container_abbrev = abbrev
            rec.field_sources["container_abbrev"] = next(s.label for s in secondary if s.container_abbrev)
        elif c.container and rec.container and norm_key(c.container) != norm_key(rec.container) \
                and abbrev_match(c.container, rec.container):
            rec.container_abbrev = c.container
            rec.field_sources["container_abbrev"] = "citation"

    # preprints: Crossref gives only the posting institution ("PeerJ"); the cited venue is more specific
    if rec.source_type == "posted-content" and c.container and norm_key(c.container) != norm_key(rec.container):
        rec.extra["institution"] = rec.container
        rec.container = c.container
        rec.field_sources["container"] = "citation (registry has only the posting institution)"
        filled = True

    # gaps
    container = c.book_title if rec.ris_type == "CHAP" else c.container
    for attr, value in (("container", container), ("volume", c.volume), ("issue", c.issue),
                        ("publisher", c.publisher), ("place", c.place), ("series", c.series),
                        ("report_type", c.report_type)):
        filled |= _fill(rec, attr, value)
    if not rec.first_page and not rec.article_number and c.first_page:
        rec.first_page, rec.last_page = c.first_page, c.last_page
        rec.field_sources["pages"] = "citation"
        filled = True
    if rec.year is None and c.year:
        rec.year = c.year
        rec.field_sources["year"] = "citation"
        filled = True
    if not rec.authors and c.authors:
        rec.authors = list(c.authors)
        rec.field_sources["authors"] = "citation"
        filled = True
    for s in secondary:
        if not rec.abstract and s.abstract:
            rec.abstract = s.abstract
            rec.field_sources["abstract"] = s.label
        for k, v in s.identifiers.items():
            rec.identifiers.setdefault(k, v)
    return rec, filled


def merge_web(c: Citation, retrieved: Record) -> Record:
    """Citation-led record confirmed by a repository or web page."""
    rec = citation_to_record(c)
    rec.provider, rec.method = retrieved.provider, retrieved.method
    rec.extra.update({k: v for k, v in retrieved.extra.items()
                      if k not in ("text_tokens",)})
    src = retrieved.label
    if not rec.title and retrieved.title:
        rec.title = retrieved.extra.get("repo_name") or retrieved.title
        rec.field_sources["title"] = src
    if not rec.authors and retrieved.authors:
        rec.authors = list(retrieved.authors)
        rec.field_sources["authors"] = src + (" (CITATION.cff)" if retrieved.provider == "github" else "")
    if rec.year is None and retrieved.year:
        rec.year, rec.date = retrieved.year, retrieved.date
        rec.field_sources["year"] = retrieved.field_sources.get("date") or f"{src} publication date"
    if not rec.version and retrieved.version:
        rec.version = retrieved.version
        rec.field_sources["version"] = src
    if rec.ris_type == "ELEC" and not rec.container and retrieved.container:
        rec.container = retrieved.container
        rec.field_sources["container"] = src
    if retrieved.abstract:
        rec.abstract = retrieved.abstract
        rec.field_sources["abstract"] = src
    if not rec.doi and retrieved.extra.get("doi_in_page"):
        rec.extra["doi_in_page"] = retrieved.extra["doi_in_page"]
    rec.field_sources["url"] = "citation"
    return rec


def build_final(c: Citation, chosen: Record | None, secondary: list[Record]) -> tuple[Record, str]:
    """Return (record to write, origin) where origin is retrieved | merged | citation."""
    if chosen is None:
        return citation_to_record(c), "citation"
    if chosen.provider in ("github", "website"):
        return merge_web(c, chosen), "merged"
    rec, filled = merge_registry(c, chosen, secondary)
    return rec, ("merged" if filled else "retrieved")


def _sim(a: str, b: str) -> float:
    from rapidfuzz import fuzz
    return fuzz.token_set_ratio(norm_key(a), norm_key(b))


def version_label(v: str) -> str:
    return re.sub(r"^(?:version|ver\.?)\s*", "", v or "", flags=re.I)
