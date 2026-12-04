"""Data structures shared by the parser, providers, matcher, writer and reports.

Everything here is plain data (dataclasses) so that per-reference results can be
written to JSON for auditing and read back for ``--resume``.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

# Confidence of the match between a retrieved record and the cited work.
HIGH = "HIGH_CONFIDENCE"
GOOD = "GOOD_MATCH"
REVIEW = "REVIEW_REQUIRED"
UNMATCHED = "UNMATCHED"
CONFIDENCE_RANK = {HIGH: 3, GOOD: 2, REVIEW: 1, UNMATCHED: 0}

# Verification status of the RIS record that was written.
VERIFIED = "VERIFIED"              # built from retrieved metadata, HIGH or GOOD match
NEEDS_REVIEW = "NEEDS_REVIEW"      # built from retrieved metadata, but the match is doubtful
FALLBACK = "FALLBACK"              # built from the citation text; nothing contradicts it
STATUS_UNMATCHED = "UNMATCHED"     # built from the citation text; evidence of a problem

MAJOR = "major"
MINOR = "minor"


@dataclass
class Person:
    family: str = ""
    given: str = ""      # full given names or initials written with periods ("L. D.")
    literal: str = ""    # organisations, consortia, teams

    @property
    def is_org(self) -> bool:
        return bool(self.literal)

    def ris(self) -> str:
        """RIS author form: 'Family, Given' for people, the bare name for organisations."""
        if self.literal:
            return self.literal
        if self.given:
            return f"{self.family}, {self.given}"
        return self.family

    def short(self) -> str:
        """Compact display form used in reports: 'Family GI' or the organisation name."""
        if self.literal:
            return self.literal
        initials = "".join(ch for ch in self.given if ch.isupper() or ch == "-")
        return f"{self.family} {initials}".strip()

    @classmethod
    def from_dict(cls, d: dict) -> "Person":
        return cls(**{k: d.get(k, "") for k in ("family", "given", "literal")})


@dataclass
class Citation:
    """Fields parsed from one entry of the user's reference list. Never modified after parsing."""
    number: int
    raw: str
    line_no: int = 0
    doi: str = ""
    doi_url: str = ""
    urls: list[str] = field(default_factory=list)
    url: str = ""                       # first URL that is not a DOI resolver link
    authors: list[Person] = field(default_factory=list)
    authors_truncated: bool = False     # "et al."
    authors_are_editors: bool = False   # "West M, Sartori A, editors."
    title: str = ""                     # as written (descriptors such as "[large language model]" kept)
    title_core: str = ""                # title without bracketed descriptors, used for matching
    descriptor: str = ""
    container: str = ""                 # journal, website, series or organisation that follows the title
    year: int | None = None
    date: str = ""                      # YYYY/MM/DD when the citation states a full publication date
    volume: str = ""
    issue: str = ""
    pages: str = ""
    first_page: str = ""
    last_page: str = ""
    version: str = ""
    access_date: str = ""               # YYYY/MM/DD (the last date when a range is given)
    access_text: str = ""               # the phrase as written, e.g. "Used 20 Aug to 1 Dec 2026"
    updated_date: str = ""              # YYYY/MM/DD from "Updated 23 Sep 2024"
    publisher: str = ""
    place: str = ""
    editors: list[Person] = field(default_factory=list)
    book_title: str = ""
    series: str = ""
    series_volume: str = ""
    conference: str = ""
    report_type: str = ""
    medium: str = ""
    extra_segments: list[str] = field(default_factory=list)
    kind: str = "unknown"
    github: dict | None = None
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "Citation":
        kw = {f.name: d[f.name] for f in fields(cls) if f.name in d}
        kw["authors"] = [Person.from_dict(p) for p in d.get("authors", [])]
        kw["editors"] = [Person.from_dict(p) for p in d.get("editors", [])]
        return cls(**kw)


@dataclass
class Record:
    """Bibliographic metadata in one normalised shape, whatever its source."""
    provider: str                        # crossref | datacite | openalex | europepmc | github | website | citation
    method: str                          # doi | title-search | repository-api | page-metadata | citation-text
    ris_type: str = "GEN"
    source_type: str = ""                # the provider's own type label
    title: str = ""
    authors: list[Person] = field(default_factory=list)
    editors: list[Person] = field(default_factory=list)
    year: int | None = None
    date: str = ""                       # YYYY/MM/DD or YYYY/MM, same source as ``year``
    other_years: list[int] = field(default_factory=list)   # online/print/issued variants
    container: str = ""
    container_abbrev: str = ""
    series: str = ""
    series_volume: str = ""
    conference: str = ""
    volume: str = ""
    issue: str = ""
    first_page: str = ""
    last_page: str = ""
    article_number: str = ""
    publisher: str = ""
    place: str = ""
    doi: str = ""
    url: str = ""
    issn: list[str] = field(default_factory=list)
    isbn: list[str] = field(default_factory=list)
    version: str = ""
    abstract: str = ""
    report_type: str = ""
    access_date: str = ""
    identifiers: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    field_sources: dict[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return PROVIDER_LABELS.get(self.provider, self.provider)

    @classmethod
    def from_dict(cls, d: dict) -> "Record":
        kw = {f.name: d[f.name] for f in fields(cls) if f.name in d}
        kw["authors"] = [Person.from_dict(p) for p in d.get("authors", [])]
        kw["editors"] = [Person.from_dict(p) for p in d.get("editors", [])]
        return cls(**kw)


PROVIDER_LABELS = {
    "crossref": "Crossref",
    "datacite": "DataCite",
    "openalex": "OpenAlex",
    "europepmc": "Europe PMC",
    "github": "GitHub",
    "website": "Website metadata",
    "citation": "Citation text",
}


@dataclass
class Discrepancy:
    """A difference between the cited reference and a retrieved record."""
    field: str
    cited: str
    retrieved: str
    severity: str = MINOR
    note: str = ""

    def text(self) -> str:
        msg = f"{self.field}: cited '{self.cited}' vs retrieved '{self.retrieved}'"
        return f"{msg} ({self.note})" if self.note else msg


@dataclass
class Conflict:
    """Two providers disagree about the same work."""
    field: str
    provider_a: str
    value_a: str
    provider_b: str
    value_b: str
    severity: str = MINOR


@dataclass
class Attempt:
    """One retrieval step, logged for the audit trail (no timings, so output stays deterministic)."""
    provider: str
    action: str          # doi-lookup | search | repo | release | page | ...
    query: str
    status: str          # found | not_found | no_match | unavailable | error | skipped | blocked
    http_status: int | None = None
    detail: str = ""


@dataclass
class Evaluation:
    """How well one retrieved record matches the citation."""
    record: Record
    confidence: str = UNMATCHED
    identity: str = "rejected"           # confirmed | plausible | rejected
    id_match: str = ""                   # doi | url | repository | ""
    title_score: float = 0.0
    title_level: str = "none"            # exact | strong | partial | weak | none
    author_check: str = "n/a"
    year_check: str = "n/a"
    discrepancies: list[Discrepancy] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "Evaluation":
        kw = {f.name: d[f.name] for f in fields(cls) if f.name in d}
        kw["record"] = Record.from_dict(d["record"])
        kw["discrepancies"] = [Discrepancy(**x) for x in d.get("discrepancies", [])]
        return cls(**kw)


@dataclass
class Outcome:
    """Everything decided for one reference."""
    citation: Citation
    final: Record
    status: str
    confidence: str
    origin: str                          # retrieved | merged | citation
    provider_label: str
    method: str
    review_reasons: list[str] = field(default_factory=list)
    discrepancies: list[Discrepancy] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    evaluations: list[Evaluation] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    duplicate_of: list[int] = field(default_factory=list)
    transient_failure: bool = False
    ris_file: str = ""
    validation_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Outcome":
        kw = {f.name: d[f.name] for f in fields(cls) if f.name in d}
        kw["citation"] = Citation.from_dict(d["citation"])
        kw["final"] = Record.from_dict(d["final"])
        kw["discrepancies"] = [Discrepancy(**x) for x in d.get("discrepancies", [])]
        kw["conflicts"] = [Conflict(**x) for x in d.get("conflicts", [])]
        kw["evaluations"] = [Evaluation.from_dict(x) for x in d.get("evaluations", [])]
        kw["attempts"] = [Attempt(**x) for x in d.get("attempts", [])]
        return cls(**kw)
