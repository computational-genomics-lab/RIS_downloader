"""Decide whether a retrieved record is the cited work, and how far the details agree.

Two separate questions are answered:

* identity  - is this the same work? (identifier match, title, first author, year)
* details   - does the citation agree with the record? (volume, pages, year, version, ...)

Confidence levels:
  HIGH_CONFIDENCE  DOI matches, title strongly matches, no author conflict, no major detail discrepancy
  GOOD_MATCH       identity confirmed, but either no DOI (URL / repository / title search) or details differ
  REVIEW_REQUIRED  identity plausible but not confirmed (partial title, author/year doubts, provider conflict)
  UNMATCHED        no candidate is plausibly the cited work
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from .models import (GOOD, HIGH, MAJOR, MINOR, REVIEW, UNMATCHED, Citation, Conflict, Discrepancy, Evaluation,
                     Person, Record)
from .providers.base import version_key
from .text import doi_key, first_initial, name_key, norm_key, numbers_in, page_key

EXACT, STRONG, PARTIAL, WEAK, NONE = "exact", "strong", "partial", "weak", "none"
LEVEL_RANK = {EXACT: 4, STRONG: 3, PARTIAL: 2, WEAK: 1, NONE: 0}
_STOP = {"of", "the", "and", "in", "for", "on", "a", "an", "de", "la", "le", "des", "der", "und", "et", "to"}
_AUTO_RELEASE_TITLE = re.compile(r"^[\w.\-]+/[\w.\-]+:\s*")
_TRAILING_VERSION = re.compile(r"(?:,\s*|\s+)(?:version|ver\.?|v)\s*\d[\w.\-]*\s*$", re.I)
_VERSION_TOKEN = re.compile(r"\bv?\d+(?:\.\d+)+[\w\-]*\b", re.I)

KIND_COMPATIBLE = {
    "journal-article": {"JOUR"}, "preprint": {"JOUR", "GEN"}, "book-chapter": {"CHAP", "CONF", "BOOK"},
    "book": {"BOOK"}, "conference-paper": {"CONF", "CHAP"}, "report": {"RPRT", "ELEC", "GEN"},
    "thesis": {"THES"}, "software": {"COMP", "GEN", "ELEC"}, "dataset": {"DATA", "GEN", "COMP"},
    "webpage": {"ELEC", "GEN", "RPRT", "COMP"},
}


@dataclass
class Thresholds:
    title_exact: float = 98
    title_strong: float = 90
    title_strong_loose: float = 95
    title_partial: float = 70
    title_partial_loose: float = 85
    page_coverage_strong: float = 0.8
    page_coverage_partial: float = 0.6
    provider_title_conflict: float = 85

    @classmethod
    def from_config(cls, cfg: dict | None) -> "Thresholds":
        cfg = cfg or {}
        return cls(**{k: float(v) for k, v in cfg.items() if k in cls.__dataclass_fields__})


# =========================================================================== titles

def title_metrics(a: str, b: str) -> tuple[float, float, float]:
    """(strict, loose, partial) similarity on normalised titles, 0-100."""
    x, y = norm_key(a), norm_key(b)
    if not x or not y:
        return 0.0, 0.0, 0.0
    strict = max(fuzz.ratio(x, y), fuzz.token_sort_ratio(x, y))
    loose = fuzz.token_set_ratio(x, y) if min(len(x.split()), len(y.split())) >= 3 else strict
    partial = fuzz.partial_ratio(x, y) if min(len(x), len(y)) >= 25 else strict
    return strict, loose, partial


def _level(strict: float, loose: float, partial: float, t: Thresholds) -> str:
    if strict >= t.title_exact:
        return EXACT
    if strict >= t.title_strong or loose >= t.title_strong_loose or partial >= t.title_strong_loose:
        return STRONG
    if strict >= t.title_partial or loose >= t.title_partial_loose:
        return PARTIAL
    return WEAK


def tool_name(title: str) -> str:
    """'gffutils: GFF and GTF ...' -> 'gffutils'; 'Flask' -> 'flask'."""
    head = title.split(":", 1)[0] if ":" in title else title
    head = _VERSION_TOKEN.sub("", head).strip()
    if len(head.split()) > 4:
        head = head.split()[0]
    return name_key(head)


def cited_title_variants(c: Citation) -> list[str]:
    out = []
    for t in (c.title_core, c.title, _TRAILING_VERSION.sub("", c.title_core or "")):
        if t and t not in out:
            out.append(t)
    return out


def record_title_variants(rec: Record) -> list[str]:
    out = [rec.title]
    if rec.title and _AUTO_RELEASE_TITLE.match(rec.title):
        out.append(_AUTO_RELEASE_TITLE.sub("", rec.title))
    for k in ("citation_title", "og_title", "ld_title", "page_title", "h1"):
        v = rec.extra.get(k)
        if v:
            out.append(v)
            # "Acceptance tests — InterMine 5.1 documentation" -> "Acceptance tests"
            head = re.split(r"\s+[—–|\-·»:]\s+", v)[0]
            if head and head != v:
                out.append(head)
    out.extend(rec.extra.get("headings", [])[:2])
    seen, uniq = set(), []
    for v in out:
        if v and v not in seen:
            seen.add(v)
            uniq.append(v)
    return uniq


def compare_titles(c: Citation, rec: Record, t: Thresholds, id_match: str) -> tuple[str, float, list[str]]:
    notes: list[str] = []
    cited = cited_title_variants(c)
    if not cited:
        # No parsable title: is the retrieved title contained in the raw citation?
        if rec.title and len(norm_key(rec.title)) >= 25:
            score = fuzz.partial_ratio(norm_key(rec.title), norm_key(c.raw))
            return (STRONG if score >= 95 else PARTIAL if score >= 85 else WEAK), score, ["compared with raw citation"]
        return NONE, 0.0, notes
    variants = record_title_variants(rec)
    best_level, best_score, best_capped = NONE, 0.0, False
    for cv in cited:
        for rv in variants:
            strict, loose, partial = title_metrics(cv, rv)
            level = _level(strict, loose, partial, t)
            na, nb = numbers_in(cv), numbers_in(rv)
            capped = bool(na and nb and na != nb and LEVEL_RANK[level] > LEVEL_RANK[PARTIAL])
            if capped:
                level = PARTIAL
            score = max(strict, loose)
            if (LEVEL_RANK[level], score) > (LEVEL_RANK[best_level], best_score):
                best_level, best_score, best_capped = level, score, capped
    if best_capped:
        notes.append("numbers in titles differ")
    # Short titles on fetched pages / repositories: containment is meaningful because the URL is the identifier.
    if id_match in ("url", "repository", "file") and LEVEL_RANK[best_level] < LEVEL_RANK[STRONG]:
        tokens = set(norm_key(c.title_core or c.title).split())
        if tokens and len(tokens) <= 2 and any(tokens <= set(norm_key(v).split()) for v in variants):
            best_level, best_score = STRONG, max(best_score, 95.0)
            notes.append("cited title contained in page title")
        coverage = rec.extra.get("title_token_coverage")
        if coverage is not None:
            if coverage >= t.page_coverage_strong and LEVEL_RANK[best_level] < LEVEL_RANK[STRONG]:
                best_level = STRONG
                notes.append(f"{coverage:.0%} of title words found in page text")
            elif coverage >= t.page_coverage_partial and LEVEL_RANK[best_level] < LEVEL_RANK[PARTIAL]:
                best_level = PARTIAL
                notes.append(f"{coverage:.0%} of title words found in page text")
    # Software and data records: the tool name is a reliable anchor when the registry title is a release title.
    if id_match in ("doi", "repository") and c.kind in ("software", "dataset", "repository-item") \
            and LEVEL_RANK[best_level] < LEVEL_RANK[STRONG]:
        name = tool_name(c.title_core or c.title)
        repo = name_key(rec.extra.get("repo_name", ""))
        rec_tokens = {name_key(x) for x in re.split(r"[\s/:_]+", rec.title)}
        if name and len(name) >= 3 and (name == repo or name in rec_tokens):
            target = STRONG if id_match == "repository" else PARTIAL
            if LEVEL_RANK[best_level] < LEVEL_RANK[target]:
                best_level = target
                notes.append("tool name matches")
    return best_level, best_score, notes


# =========================================================================== authors

def _people(ps: list[Person]) -> list[Person]:
    return [p for p in ps if not p.is_org and p.family]


def _orgs(ps: list[Person]) -> list[Person]:
    return [p for p in ps if p.is_org]


def compare_authors(c: Citation, rec: Record) -> tuple[str, list[Discrepancy]]:
    cited = c.authors
    retrieved = rec.authors or (rec.editors if c.authors_are_editors else [])
    if not cited:
        return "n/a", []
    if not retrieved:
        owner = " ".join(x for x in (rec.extra.get("owner_name", ""), rec.extra.get("owner_login", "")) if x)
        if owner:   # GitHub: the owner is not necessarily the author, so only a positive signal counts
            first = cited[0]
            key = name_key(first.literal or first.family)
            return ("match" if key and key in name_key(owner) else "n/a"), []
        return "n/a", []
    out: list[Discrepancy] = []
    cp, rp = _people(cited), _people(retrieved)
    for org in _orgs(cited):
        if not any(fuzz.token_set_ratio(norm_key(org.literal), norm_key(o.literal)) >= 85 for o in _orgs(retrieved)):
            out.append(Discrepancy("group author", org.literal, "; ".join(o.literal for o in _orgs(retrieved)) or "-",
                                   MINOR, "group author not listed in the record"))
    if not cp or not rp:
        co, ro = _orgs(cited), _orgs(retrieved)
        if co and ro and not cp and not rp:
            same = fuzz.token_set_ratio(norm_key(co[0].literal), norm_key(ro[0].literal)) >= 85
            return ("match" if same else "mismatch"), out
        return "n/a", out
    rec_keys = [name_key(p.family) for p in rp]
    first_ok = name_key(cp[0].family) == rec_keys[0]
    found = [p for p in cp if name_key(p.family) in rec_keys]
    overlap = len(found) / len(cp)
    if first_ok and overlap >= 0.6:
        result = "match"
    elif first_ok or overlap >= 0.5:
        result = "partial"
    else:
        result = "mismatch"
    if not first_ok:
        out.append(Discrepancy("first author", cp[0].short(), rp[0].short(),
                               MAJOR if result == "mismatch" else MINOR))
    elif cp[0].given and rp[0].given and first_initial(cp[0].given) != first_initial(rp[0].given):
        out.append(Discrepancy("first author initials", cp[0].short(), rp[0].short(), MINOR))
    missing = [p.family for p in cp if name_key(p.family) not in rec_keys]
    if missing and result != "mismatch":
        out.append(Discrepancy("authors", ", ".join(missing), f"{len(retrieved)} authors in record", MINOR,
                               "cited author(s) not found in record"))
    if not c.authors_truncated and len(cited) != len(retrieved) and result != "mismatch":
        out.append(Discrepancy("author count", str(len(cited)), str(len(retrieved)), MINOR,
                               "citation lists all authors without 'et al.'"))
    return result, out


# =========================================================================== other fields

def abbrev_match(short: str, full: str) -> bool:
    """True if every word of ``short`` is a prefix of successive words of ``full`` ('Nat Methods'/'Nature Methods')."""
    a = [w for w in norm_key(short).split() if w not in _STOP]
    f = [w for w in norm_key(full).split() if w not in _STOP]
    if not a or not f:
        return False
    j = 0
    for word in a:
        while j < len(f) and not f[j].startswith(word):
            j += 1
        if j == len(f):
            return False
        j += 1
    return True


def compare_year(c: Citation, rec: Record) -> tuple[str, list[Discrepancy]]:
    if not c.year or not rec.year:
        return "n/a", []
    years = {rec.year, *rec.other_years}
    if c.year in years:
        return "match", []
    diff = min(abs(c.year - y) for y in years)
    if diff == 1:
        return "near", [Discrepancy("year", str(c.year), str(rec.year), MINOR, "one year apart")]
    return "mismatch", [Discrepancy("year", str(c.year), str(rec.year), MAJOR)]


def compare_details(c: Citation, rec: Record) -> list[Discrepancy]:
    out: list[Discrepancy] = []
    if c.doi and rec.doi and doi_key(c.doi) != doi_key(rec.doi):
        concept = rec.extra.get("cited_concept_doi", "")
        if concept and doi_key(concept) == doi_key(c.doi):
            out.append(Discrepancy("DOI", c.doi, rec.doi, MINOR, "cited DOI is the concept (all-versions) DOI; "
                                   "the version-specific DOI is shown"))
        else:
            out.append(Discrepancy("DOI", c.doi, rec.doi, MAJOR))
    if c.kind in ("journal-article", "preprint") and c.container and (rec.container or rec.container_abbrev):
        if not any(abbrev_match(x, y) for x, y in ((c.container, rec.container), (c.container, rec.container_abbrev),
                                                    (rec.container, c.container), (rec.container_abbrev, c.container))
                   if x and y):
            out.append(Discrepancy("journal", c.container, rec.container or rec.container_abbrev, MINOR))
    if c.volume and rec.volume and c.volume.strip().lower() != rec.volume.strip().lower():
        out.append(Discrepancy("volume", c.volume, rec.volume, MAJOR))
    if c.issue and rec.issue and norm_key(c.issue) != norm_key(rec.issue):
        out.append(Discrepancy("issue", c.issue, rec.issue, MINOR))
    cited_first = page_key(c.first_page)
    rec_first = page_key(rec.first_page) or page_key(rec.article_number)
    if cited_first and rec_first and cited_first != rec_first:
        out.append(Discrepancy("pages", c.pages, "-".join(x for x in (rec.first_page or rec.article_number,
                                                                       rec.last_page) if x), MAJOR,
                               "first page / article number differs"))
    elif c.last_page and rec.last_page and page_key(c.last_page) != page_key(rec.last_page):
        out.append(Discrepancy("pages", c.pages, f"{rec.first_page}-{rec.last_page}", MINOR, "last page differs"))
    if c.version and rec.version and version_key(c.version) != version_key(rec.version):
        note = "record is the concept (all-versions) DOI" if rec.extra.get("is_concept") else ""
        out.append(Discrepancy("version", c.version, rec.version, MAJOR, note))
    if c.version and rec.extra.get("version_requested") and not rec.extra.get("version_found"):
        out.append(Discrepancy("version", c.version, "not found", MAJOR, "cited version not among GitHub releases/tags"))
    if c.version and "version_in_text" in rec.extra and not rec.extra["version_in_text"]:
        out.append(Discrepancy("version", c.version, "not stated in document", MINOR))
    compatible = KIND_COMPATIBLE.get(c.kind)
    if compatible and rec.ris_type not in compatible:
        out.append(Discrepancy("type", c.kind, f"{rec.ris_type} ({rec.source_type})", MINOR,
                               "citation and record describe different kinds of work"))
    for upd in rec.extra.get("updated_by", []):
        if upd.get("type", "").lower() in ("retraction", "withdrawal", "removal", "expression_of_concern"):
            out.append(Discrepancy("status", "published", upd["type"], MAJOR, f"notice {upd.get('doi', '')}"))
    if rec.extra.get("state") and rec.extra["state"] != "findable":
        out.append(Discrepancy("DOI state", "findable", rec.extra["state"], MAJOR, "DOI is not publicly findable"))
    if rec.extra.get("renamed"):
        out.append(Discrepancy("repository", rec.extra.get("repo_name", ""), rec.extra.get("repo_full_name", ""),
                               MINOR, "repository was renamed or moved"))
    if rec.extra.get("archived"):
        out.append(Discrepancy("repository", "active", "archived", MINOR, "repository is archived (read-only)"))
    return out


# =========================================================================== evaluation

def evaluate(c: Citation, rec: Record, id_match: str, t: Thresholds) -> Evaluation:
    ev = Evaluation(record=rec, id_match=id_match)
    if rec.extra.get("dead"):
        ev.reasons.append(f"{rec.url} returned HTTP {rec.extra.get('http_status')}")
        return ev
    ev.title_level, ev.title_score, notes = compare_titles(c, rec, t, id_match)
    ev.reasons.extend(notes)
    ev.author_check, author_disc = compare_authors(c, rec)
    ev.year_check, year_disc = compare_year(c, rec)
    ev.discrepancies = author_disc + year_disc + compare_details(c, rec)
    if ev.title_level in (PARTIAL, WEAK):
        ev.discrepancies.insert(0, Discrepancy("title", c.title_core or c.title, rec.title,
                                               MAJOR if ev.title_level == WEAK else MINOR,
                                               f"similarity {ev.title_score:.0f}"))
    level = LEVEL_RANK[ev.title_level]
    if id_match:
        if level >= LEVEL_RANK[STRONG] and ev.author_check != "mismatch":
            ev.identity = "confirmed"
        elif level == LEVEL_RANK[PARTIAL] and ev.author_check == "match" and ev.year_check != "mismatch":
            ev.identity = "confirmed"
        elif level >= LEVEL_RANK[PARTIAL] or (ev.title_level == NONE and ev.author_check == "match"):
            ev.identity = "plausible"
        elif id_match in ("url", "file") and ev.title_level in (WEAK, NONE):
            ev.identity = "plausible"
            ev.reasons.append("page exists but its title does not resemble the cited title")
        else:
            ev.identity = "rejected"
    else:
        good_year = ev.year_check in ("match", "near")
        if level >= LEVEL_RANK[STRONG] and ev.author_check == "match" and good_year:
            ev.identity = "confirmed"
        elif level >= LEVEL_RANK[STRONG] and ev.author_check in ("match", "partial", "n/a") \
                and ev.year_check in ("match", "near", "n/a"):
            ev.identity = "plausible"
        elif level == LEVEL_RANK[PARTIAL] and ev.author_check == "match" and ev.year_check == "match":
            ev.identity = "plausible"
        else:
            ev.identity = "rejected"
    majors = [d for d in ev.discrepancies if d.severity == MAJOR]
    if ev.identity == "confirmed":
        ev.confidence = HIGH if (id_match == "doi" and level >= LEVEL_RANK[STRONG] and not majors) else GOOD
    elif ev.identity == "plausible":
        ev.confidence = REVIEW
    else:
        ev.confidence = UNMATCHED
    return ev


# =========================================================================== provider conflicts

def compare_records(a: Record, b: Record, t: Thresholds) -> list[Conflict]:
    """Differences between two records that describe the same DOI."""
    out: list[Conflict] = []

    def add(field, va, vb, severity):
        out.append(Conflict(field, a.label, str(va), b.label, str(vb), severity))

    if a.title and b.title:
        strict, loose, _ = title_metrics(a.title, b.title)
        if max(strict, loose) < t.provider_title_conflict:
            add("title", a.title, b.title, MAJOR)
    if a.year and b.year and b.year not in {a.year, *a.other_years} and a.year not in {b.year, *b.other_years}:
        diff = min(abs(b.year - y) for y in {a.year, *a.other_years})
        add("year", a.year, b.year, MINOR if diff <= 1 else MAJOR)
    if a.volume and b.volume and a.volume.strip().lower() != b.volume.strip().lower():
        add("volume", a.volume, b.volume, MAJOR)
    if a.issue and b.issue and norm_key(a.issue) != norm_key(b.issue):
        add("issue", a.issue, b.issue, MINOR)
    pa = page_key(a.first_page) or page_key(a.article_number)
    pb = page_key(b.first_page) or page_key(b.article_number)
    if pa and pb and pa != pb:
        add("first page", a.first_page or a.article_number, b.first_page or b.article_number, MAJOR)
    ap, bp = _people(a.authors), _people(b.authors)
    if ap and bp and name_key(ap[0].family) != name_key(bp[0].family):
        # OpenAlex splits display names heuristically: accept the family name anywhere in the other first name.
        if name_key(ap[0].family) not in name_key(bp[0].family + bp[0].given):
            add("first author", ap[0].short(), bp[0].short(), MAJOR)
    if a.authors and b.authors and len(a.authors) != len(b.authors):
        add("author count", len(a.authors), len(b.authors), MINOR)
    if a.doi and b.doi and doi_key(a.doi) != doi_key(b.doi):
        add("DOI", a.doi, b.doi, MAJOR)
    return out
