"""Read reference lists (.txt / .csv) and parse each citation into structured fields.

The parser is tuned for Vancouver/NLM-style references ("Journal. 2016;44:D733-45" and
"Journal 2016;44:D733-45") but degrades gracefully for other styles: DOI/URL extraction is style-independent, and the
matcher can fall back to comparing retrieved titles against the raw citation text.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from pathlib import Path

from .models import Citation, Person, Record
from .text import (
    _PARTICLES, DOI_FIND_RE, PartialDate, URL_FIND_RE, clean_doi, clean_text, extract_urls, find_dates,
    initials_to_given, is_doi_url, is_initials, normalize_dashes, parse_date_phrase, split_pages,
)

log = logging.getLogger(__name__)


class InputError(ValueError):
    """The input file cannot be used as a reference list."""


# =========================================================================== loading

_NUMBER_RE = re.compile(r"^\s*(?:\[(\d{1,5})\]|(\d{1,5})[.)])\s+(?=\S)")
_HEADING_RE = re.compile(r"^(?:#+\s*)?(?:references?(?:\s+cited)?|bibliography|literature(?:\s+cited)?|"
                         r"works\s+cited|citations?|sources)\s*:?$", re.I)
_NUM_HEADERS = {"number", "no", "no.", "num", "#", "ref", "ref_no", "ref no", "refno", "reference_number",
                "reference number", "id", "n"}
_TEXT_HEADERS = {"reference", "citation", "text", "ref_text", "reference_text", "original_reference",
                 "original reference", "bibliography", "entry"}


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        log.warning("%s is not valid UTF-8; decoding as Windows-1252. Save the file as UTF-8 to be safe.", path)
        return raw.decode("cp1252", errors="replace")


def load_references(path: str | Path) -> list[Citation]:
    """Load and parse a reference list ("-" reads standard input). Raises InputError for unusable input."""
    if str(path) == "-":
        import sys
        p, suffix = Path("<stdin>"), ".txt"
        text = sys.stdin.read()
    else:
        p = Path(path)
        if p.is_dir():
            raise InputError(f"{p} is a folder; give the reference-list file inside it (.txt, .csv or .tsv).")
        if not p.is_file():
            raise InputError(f"Input file not found: {p}")
        suffix = p.suffix.lower()
        if suffix in {".bib", ".bibtex", ".ris", ".nbib", ".enw"}:
            raise InputError(f"{suffix} input is not supported: if you already have {suffix} records you do not "
                             "need this tool. Supply a plain-text reference list (.txt) or a .csv/.tsv file.")
        text = _read_text(p)
    entries = _entries_from_csv(text, suffix) if suffix in {".csv", ".tsv"} else _entries_from_text(text)
    if not entries:
        raise InputError(f"No references found in {p}.")
    counts: dict[int, int] = {}
    for num, _, _ in entries:
        counts[num] = counts.get(num, 0) + 1
    dups = sorted(n for n, k in counts.items() if k > 1)
    if dups:
        raise InputError("Duplicate reference numbers in input (numbering must be unique): "
                         + ", ".join(map(str, dups)))
    nums = [n for n, _, _ in entries]
    if nums != sorted(nums):
        log.warning("Reference numbers are not in ascending order; original numbers are kept.")
    gaps = sorted(set(range(min(nums), max(nums) + 1)) - set(nums))
    if gaps:
        log.warning("Reference numbers missing from the input: %s", ", ".join(map(str, gaps)))
    return [parse_citation(num, raw, line_no) for num, raw, line_no in entries]


def _entries_from_text(text: str) -> list[tuple[int, str, int]]:
    entries: list[list] = []
    leading: list[tuple[str, int]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = _NUMBER_RE.match(line)
        if m:
            entries.append([int(m.group(1) or m.group(2)), line[m.end():].strip(), line_no])
        elif entries:
            entries[-1][1] += " " + line.strip()          # wrapped continuation line
        else:
            leading.append((line.strip(), line_no))
    if not entries:
        # No numbering at all: one reference per non-empty line, numbered in order.
        if leading and _HEADING_RE.match(leading[0][0]):
            leading = leading[1:]
        log.warning("No numbered references found; treating each of the %d non-empty line(s) as one reference, "
                    "numbered from 1.", len(leading))
        return [(i, raw, ln) for i, (raw, ln) in enumerate(leading, 1)]
    other = [ln for ln, _ in leading if not _HEADING_RE.match(ln)]
    if other:
        log.warning("Ignored %d line(s) before the first numbered reference: %r", len(other), other[0][:60])
    return [(n, raw, ln) for n, raw, ln in entries]


def _entries_from_csv(text: str, suffix: str) -> list[tuple[int, str, int]]:
    if suffix == ".tsv":
        delimiter = "\t"
    else:
        try:
            delimiter = csv.Sniffer().sniff(text[:4096], delimiters=",;\t").delimiter
        except csv.Error:
            delimiter = ","
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
    if not rows:
        return []
    header = [h.strip().lower() for h in rows[0]]
    num_col = next((i for i, h in enumerate(header) if h in _NUM_HEADERS), None)
    text_col = next((i for i, h in enumerate(header) if h in _TEXT_HEADERS), None)
    body = rows[1:] if (num_col is not None or text_col is not None) else rows
    if text_col is None:
        # Headerless: (number, text) if the first column is numeric, else the longest column is the text.
        if all(len(r) >= 2 and r[0].strip().isdigit() for r in body):
            num_col, text_col = 0, 1
        else:
            widths = [sum(len(r[i]) for r in body if i < len(r)) for i in range(max(map(len, body)))]
            text_col = widths.index(max(widths))
    out = []
    for i, row in enumerate(body, 1):
        if text_col >= len(row) or not row[text_col].strip():
            continue
        raw = clean_text(row[text_col])
        m = _NUMBER_RE.match(raw)
        if num_col is not None and num_col < len(row) and row[num_col].strip().isdigit():
            num = int(row[num_col])
            if m and int(m.group(1) or m.group(2)) == num:
                raw = raw[m.end():].strip()
        elif m:
            num, raw = int(m.group(1) or m.group(2)), raw[m.end():].strip()
        else:
            num = i
        out.append((num, raw, i + (1 if body is not rows else 0)))
    return out


# =========================================================================== citation parsing

_ACCESS_KW = r"(?:accessed(?:\s+on)?|last\s+accessed|date\s+accessed|cited|retrieved(?:\s+on)?|viewed|consulted|used)"
_UPDATE_KW = r"(?:last\s+updated|updated(?:\s+on)?|last\s+modified)"
_DATE_TAIL = r"[^.;\]]*?\d{4}(?:-\d{1,2}-\d{1,2}|\s+[A-Za-z]{3,9}\.?\s+\d{1,2}\b)?"
_ACCESS_RE = re.compile(rf"(?P<kw>{_ACCESS_KW})\b[:\s]+(?P<when>{_DATE_TAIL})", re.I)
_UPDATE_RE = re.compile(rf"(?P<kw>{_UPDATE_KW})\b[:\s]+(?P<when>{_DATE_TAIL})", re.I)
_BRACKET_DATE_RE = re.compile(r"\[\s*(?P<kw>cited|accessed|updated|modified)\s+(?P<when>[^\]]+)\]", re.I)

_JOURNAL_DETAIL_RE = re.compile(
    r"^(?P<year>(?:1[5-9]|20)\d{2})[a-z]?(?:\s+(?P<mon>[A-Za-z]{3,9})\.?(?:\s+(?P<day>\d{1,2}))?)?"
    r"\s*;\s*(?P<vol>[^:(;]*?)\s*(?:\((?P<iss>[^)]*)\))?\s*(?::\s*(?P<pages>.+))?$")
# "Nat Microbiol 2020;5:1192-201" -- journal and details in one segment (no period before the year).
_JOURNAL_WITH_DETAIL_RE = re.compile(
    r"^(?P<journal>[^\W\d_][^;:]*?[^\W\d_.,])\.?,?\s+(?P<detail>(?:1[5-9]|20)\d{2}[a-z]?"
    r"(?:\s+[A-Za-z]{3,9}\.?(?:\s+\d{1,2})?)?\s*;.+)$")
_VERSION_SEG_RE = re.compile(
    r"^(?:(?P<medium>(?:R|Python|Perl|Julia|Bioconductor|Java|Ruby|Rust|Node|npm)\s+package|software|"
    r"computer\s+program)\s*,?\s*)?(?:version|ver\.?|v\.?)\s*(?P<ver>\d[\w.\-+]*)$", re.I)
_YEAR_SEG_RE = re.compile(r"^(?:c\.?\s*|©\s*)?(?P<year>(?:1[5-9]|20)\d{2})[a-z]?$")
_PLACE_PUB_YEAR_RE = re.compile(
    r"^(?P<place>[^:;]{2,60}?)\s*:\s*(?P<pub>[^;]+?)\s*;\s*(?P<year>(?:1[5-9]|20)\d{2})[a-z]?(?:\b.*)?$")
_PUB_YEAR_RE = re.compile(r"^(?P<pub>[^:;]{2,120}?)\s*;\s*(?P<year>(?:1[5-9]|20)\d{2})[a-z]?$")
_PLACE_PUB_RE = re.compile(r"^(?P<place>[A-Z][\w .'-]{1,40}?)\s*:\s*(?P<pub>[A-Z].+)$")
_PAGES_SEG_RE = re.compile(r"^(?:pp?\.|pp)\s*(?P<pages>[\w]+(?:\s*[-–—]\s*[\w]+)?)$", re.I)
_SERIES_RE = re.compile(r"^(?P<series>.+?),?\s+(?:vol\.?|volume)\s*(?P<num>[\w-]+)$", re.I)
_CONF_ACRONYM_RE = re.compile(r"^[A-Z][A-Za-z&-]*[A-Z][A-Za-z&-]*\s*'?(?:\d{2}|\d{4})$")
_REPORT_TYPE_RE = re.compile(
    r"\b(working\s+draft|editor'?s\s+draft|candidate\s+recommendation|proposed\s+recommendation|"
    r"recommendation|technical\s+report|technical\s+note|white\s+paper|report\s+no|standard|specification|"
    r"rfc\s*\d+|internet[- ]draft|preprint|thesis|dissertation)\b", re.I)
_IN_RE = re.compile(r"^In:\s*(?P<rest>.+)$")
_EDITOR_TAIL_RE = re.compile(r",?\s*\b(?:editors?|eds?)\.?\s*$", re.I)
_ET_AL_RE = re.compile(r",?\s*\bet\s+al\.?\s*$", re.I)
_DESCRIPTOR_RE = re.compile(r"\s*\[(?P<d>[^\[\]]{2,60})\]\s*$")
_EMBEDDED_VERSION_RES = [
    re.compile(r"(?:,\s*|\s+)(?:version|ver\.?)\s+(?P<ver>\d[\w.\-]*)\s*$", re.I),   # "..., version 1.26"
    re.compile(r"\bv(?P<ver>\d+(?:\.\d+)+[\w\-]*)\b"),                               # "Funannotate v1.8.1"
    re.compile(r"^[\w.\-]+\s+(?P<ver>\d+\.\d+(?:\.\d+)*(?:[-.]?\w+)?)$"),            # "mytool 0.7.0"
]

REPOSITORY_NAMES = {"zenodo", "figshare", "bioconductor", "cran", "pypi", "github", "gitlab", "dryad", "osf",
                    "software heritage", "bitbucket", "sourceforge", "conda-forge", "bioconda", "dataverse",
                    "harvard dataverse", "mendeley data", "code ocean"}
PREPRINT_SERVERS = ("biorxiv", "medrxiv", "arxiv", "peerj preprints", "peerj prepr", "research square",
                    "ssrn", "preprints.org", "chemrxiv", "osf preprints", "authorea", "techrxiv", "zenodo preprint")
DATACITE_PREFIXES = {"10.5281", "10.18129", "10.6084", "10.5061", "10.17605", "10.7910", "10.4121",
                     "10.24433", "10.25386", "10.48550", "10.57967", "10.5066", "10.17632", "10.15468"}
_DATA_WORDS = re.compile(r"\b(data(?:set)?s?|results?|benchmark(?:s|ing)?|supplementary|measurements?|"
                         r"source\s+data|raw\s+reads)\b", re.I)
_SOFTWARE_WORDS = re.compile(r"\b(software|toolkit|toolbox|tools?|library|package|pipeline|framework|engine|"
                             r"suite|program|plugin|application|cli|sdk|api)\b", re.I)
_SOFTWARE_DESCRIPTORS = re.compile(r"language model|software|computer program|program|app\b|application|"
                                   r"source code|chatbot|model", re.I)
_ORG_WORDS = re.compile(r"\b(consortium|team|project|foundation|group|organi[sz]ation|institute|center|centre|"
                        r"society|association|committee|network|initiative|agency|council|office|university|"
                        r"laboratory|inc|ltd|llc|gmbh|corporation|working\s+group)\b", re.I)
_GITHUB_RE = re.compile(r"^https?://(?:www\.)?github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?"
                        r"(?:/(?P<rest>[^?#]*))?(?:[?#].*)?$", re.I)
_GITHUB_RESERVED = {"orgs", "topics", "sponsors", "marketplace", "features", "about", "settings", "search"}

_ABBREVIATIONS = {"e.g", "i.e", "vs", "Vol", "vol", "No", "no", "pp", "p", "ed", "eds", "Ed", "Eds", "Inc",
                  "Ltd", "Co", "Corp", "St", "Dr", "Jr", "Sr", "Mr", "Mrs", "Ms", "Prof", "Fig", "approx",
                  "ca", "cf", "U.S", "U.K", "Rev", "Suppl", "Pt"}

KIND_TO_RIS = {
    "journal-article": "JOUR", "preprint": "JOUR", "book-chapter": "CHAP", "book": "BOOK",
    "conference-paper": "CONF", "report": "RPRT", "thesis": "THES", "software": "COMP", "dataset": "DATA",
    "webpage": "ELEC", "repository-item": "GEN", "unknown": "GEN",
}


def split_segments(text: str) -> list[str]:
    """Split a citation into '. '-separated segments without breaking abbreviations or APA initials."""
    segments, start = [], 0
    for m in re.finditer(r"[.?!]\s+", text):
        end = m.start()
        token = re.search(r"(\S+)$", text[start:end])
        word = token.group(1) if token else ""
        following = text[m.end():m.end() + 6]
        if m.group(0)[0] == "." and word.rstrip(".") in _ABBREVIATIONS:
            continue
        # APA-style initials ("Smith, J. A., & Doe, B. (2020)") stay inside the author segment.
        if (m.group(0)[0] == "." and len(word) == 1 and word.isalpha() and word.isupper()
                and re.match(r"(?:[^\W\d_]\.|\(|&|and\s|,)", following)):
            continue
        keep = m.group(0)[0] if m.group(0)[0] in "?!" else ""
        seg = (text[start:end] + keep).strip()
        if seg:
            segments.append(seg)
        start = m.end()
    tail = text[start:].strip().rstrip(".").strip()
    if tail:
        segments.append(tail)
    return segments


def parse_authors(segment: str) -> tuple[list[Person], bool, bool]:
    """Return (people, truncated_with_et_al, are_editors) for an author segment."""
    s = segment.strip().rstrip(".").strip()
    editors = False
    m = _EDITOR_TAIL_RE.search(s)
    if m and m.start() > 0:
        editors, s = True, s[:m.start()]
    truncated = False
    m = _ET_AL_RE.search(s)
    if m:
        truncated, s = True, s[:m.start()]
    s = re.sub(r"\(\s*(?:1[5-9]|20)\d{2}[a-z]?[^)]*\)\s*$", "", s).strip()   # APA "(2020)"
    parts = [p.strip() for p in re.split(r"\s*[;,]\s*(?:&\s*|and\s+)?|\s+(?:and|&)\s+", s) if p.strip()]
    merged: list[str] = []
    for part in parts:
        # "Smith, J. A." -> the initials attach to the preceding family name.
        if merged and re.fullmatch(r"(?:[^\W\d_]\.?\s*-?\s*){1,4}", part) and "." in part \
                and not is_initials(merged[-1].split()[-1]):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return [_to_person(p) for p in merged], truncated, editors


def _to_person(text: str) -> Person:
    toks = text.split()
    if len(toks) >= 2 and not _ORG_WORDS.search(text):
        # "Smith J. A." (APA after merging) / "J. A. Smith" (given-first with dotted initials)
        if all(re.fullmatch(r"[^\W\d_]\.(?:-[^\W\d_]\.)?", t) for t in toks[1:]):
            return Person(family=toks[0], given=" ".join(toks[1:]))
        if all(re.fullmatch(r"(?:[^\W\d_]\.)+(?:-[^\W\d_]\.)?", t) for t in toks[:-1]) and toks[-1][:1].isupper():
            return Person(family=toks[-1], given=" ".join(toks[:-1]))
        # Vancouver: "O'Leary NA", "Chao K-H", "van der Berg J"
        last, family_tokens = toks[-1], toks[:-1]
        capitalised = [t for t in family_tokens if t[:1].isupper() and t.lower() not in _PARTICLES]
        if is_initials(last) and len(capitalised) <= 2:
            return Person(family=" ".join(family_tokens), given=initials_to_given(last))
    return Person(literal=text)


def _parse_journal_detail(seg: str) -> dict | None:
    m = _JOURNAL_DETAIL_RE.match(normalize_dashes(seg))
    if not m:
        return None
    d = {k: (v or "").strip() for k, v in m.groupdict().items()}
    if not (d["vol"] or d["iss"] or d["pages"]):
        return None
    return d


def _split_joined_journal(rest: list[str]) -> list[str]:
    """Split "Journal 2020;5:1-9" into ["Journal", "2020;5:1-9"] when no segment is already a detail."""
    if any(i >= 2 and _parse_journal_detail(s) for i, s in enumerate(rest)):
        return rest
    for i, seg in enumerate(rest):
        if i < 1:
            continue
        m = _JOURNAL_WITH_DETAIL_RE.match(normalize_dashes(seg).strip())
        if m and _parse_journal_detail(m.group("detail")) and len(m.group("journal").split()) <= 12:
            return rest[:i] + [m.group("journal").strip(), m.group("detail").strip()] + rest[i + 1:]
    return rest


def _detect_github(urls: list[str]) -> dict | None:
    for u in urls:
        m = _GITHUB_RE.match(u)
        if not m or m.group("owner").lower() in _GITHUB_RESERVED:
            continue
        rest = (m.group("rest") or "").strip("/")
        info = {"owner": m.group("owner"), "repo": m.group("repo"), "url": u, "kind": "repo", "ref": "", "path": ""}
        parts = rest.split("/") if rest else []
        if len(parts) >= 3 and parts[0] in ("blob", "raw"):
            info.update(kind="file", ref=parts[1], path="/".join(parts[2:]))
        elif len(parts) >= 2 and parts[0] == "tree":
            info.update(kind="tree", ref=parts[1], path="/".join(parts[2:]))
        elif len(parts) >= 3 and parts[0] == "releases" and parts[1] == "tag":
            info.update(kind="release", ref="/".join(parts[2:]))
        return info
    return None


def _strip_phrases(work: str, c: Citation) -> str:
    """Pull access/update dates out of the text and return the text without them."""
    spans: list[tuple[int, int]] = []
    for m in _BRACKET_DATE_RE.finditer(work):
        first, last = parse_date_phrase(m.group("when"))
        if not last:
            continue
        if m.group("kw").lower() in ("cited", "accessed"):
            c.access_date, c.access_text = last.ris(), m.group(0).strip("[] ")
        else:
            c.updated_date = last.ris()
        spans.append(m.span())
    for rx, is_access in ((_ACCESS_RE, True), (_UPDATE_RE, False)):
        for m in rx.finditer(work):
            if any(s <= m.start() < e for s, e in spans):
                continue
            before = work[:m.start()].rstrip()
            if before and before[-1] not in ".;,])":
                continue                       # keyword inside a title ("methods used to ...")
            first, last = parse_date_phrase(m.group("when"))
            if not last or not last.month:
                continue
            if is_access:
                if not c.access_date:
                    c.access_date, c.access_text = last.ris(), m.group(0).strip()
            elif not c.updated_date:
                c.updated_date = last.ris()
            spans.append(m.span())
    for s, e in sorted(spans, reverse=True):
        work = work[:s] + " . " + work[e:]
    return work


def parse_citation(number: int, raw: str, line_no: int = 0) -> Citation:
    """Parse one reference. Never raises: problems are recorded in ``Citation.warnings``."""
    text = clean_text(raw)
    c = Citation(number=number, raw=text, line_no=line_no)

    # --- identifiers -------------------------------------------------------------------
    c.urls = extract_urls(text)
    for u in c.urls:
        if is_doi_url(u) and not c.doi:
            c.doi, c.doi_url = clean_doi(u), u
    if not c.doi:
        m = re.search(r"\bdoi:?\s*(10\.\d{4,9}/\S+)", text, re.I)
        bare = DOI_FIND_RE.search(URL_FIND_RE.sub(" ", text))
        c.doi = clean_doi(m.group(1)) if m else (clean_doi(bare.group(0)) if bare else "")
    c.url = next((u for u in c.urls if not is_doi_url(u)), "")
    c.github = _detect_github(c.urls)

    # --- dates that are not publication dates -------------------------------------------
    work = _strip_phrases(text, c)
    work = URL_FIND_RE.sub(" ", work)
    work = re.sub(r"\bdoi:?\s*10\.\d{4,9}/\S+", " ", work, flags=re.I)
    work = DOI_FIND_RE.sub(" ", work)
    work = re.sub(r"\b(?:Available\s+(?:from|at)|Retrieved\s+from|URL)\s*:?", " ", work, flags=re.I)
    work = re.sub(r"\[\s*(?:Internet|online|web\s*page|homepage)\s*\]", " ", work, flags=re.I)
    work = re.sub(r"\s+([.,;:])", r"\1", work)
    work = re.sub(r"(?:\.\s*){2,}", ". ", work)
    work = re.sub(r"\s+", " ", work).strip().strip(".").strip()

    segs = split_segments(work)
    if not segs:
        c.warnings.append("no bibliographic text besides identifiers")
        c.kind = "unknown"
        return c

    # --- authors and title ---------------------------------------------------------------
    if len(segs) >= 2:
        c.authors, c.authors_truncated, c.authors_are_editors = parse_authors(segs[0])
        rest = segs[1:]
    else:
        rest = segs

    rest = _split_joined_journal(rest)
    detail_idx = next((i for i, s in enumerate(rest) if i >= 2 and _parse_journal_detail(s)), None)
    if detail_idx is not None:
        c.title = ". ".join(rest[:detail_idx - 1])
        c.container = rest[detail_idx - 1]
        d = _parse_journal_detail(rest[detail_idx])
        c.year = int(d["year"])
        if d["mon"]:
            pd = PartialDate(c.year, _month(d["mon"]), int(d["day"]) if d["day"] else None)
            c.date = pd.ris() if pd.month else ""
        c.volume, c.issue, c.pages = d["vol"], d["iss"], d["pages"]
        c.first_page, c.last_page = split_pages(c.pages)
        leftovers = rest[detail_idx + 1:]
    else:
        c.title = rest[0] if rest else ""
        leftovers = rest[1:]

    m = _DESCRIPTOR_RE.search(c.title)
    if m:
        c.descriptor = m.group("d").strip()
        c.title_core = c.title[:m.start()].strip()
    else:
        c.title_core = c.title

    # --- remaining segments ----------------------------------------------------------------
    unassigned: list[str] = []
    expect_book_title = False
    for seg in leftovers:
        seg_n = normalize_dashes(seg).strip()
        low = seg_n.lower()
        if expect_book_title:
            c.book_title, expect_book_title = seg_n, False
            continue
        m = _IN_RE.match(seg_n)
        if m:
            inner = m.group("rest")
            if _EDITOR_TAIL_RE.search(inner):
                c.editors, _, _ = parse_authors(_EDITOR_TAIL_RE.sub("", inner))
                expect_book_title = True
            else:
                c.book_title = inner
            continue
        m = _VERSION_SEG_RE.match(seg_n)
        if m:
            c.version = m.group("ver")
            if m.group("medium"):
                c.medium = m.group("medium")
            continue
        m = _YEAR_SEG_RE.match(seg_n)
        if m:
            _set_year(c, int(m.group("year")))
            continue
        m = _PLACE_PUB_YEAR_RE.match(seg_n)
        if m and len(m.group("place").split()) <= 4:
            c.place, c.publisher = m.group("place").strip(), m.group("pub").strip()
            _set_year(c, int(m.group("year")))
            continue
        m = _PUB_YEAR_RE.match(seg_n)
        if m:
            c.publisher = m.group("pub").strip()
            _set_year(c, int(m.group("year")))
            continue
        m = _PAGES_SEG_RE.match(seg_n)
        if m and re.search(r"\d", m.group("pages")):
            c.pages = m.group("pages")
            c.first_page, c.last_page = split_pages(c.pages)
            continue
        dates = find_dates(seg_n)
        if len(dates) == 1 and dates[0].start == 0 and dates[0].end == len(seg_n) and dates[0].month:
            c.date = dates[0].ris()
            _set_year(c, dates[0].year)
            continue
        m = _SERIES_RE.match(seg_n)
        if m:
            c.series, c.series_volume = m.group("series").strip(), m.group("num")
            continue
        if _CONF_ACRONYM_RE.match(seg_n):
            c.conference = seg_n
            continue
        if low in REPOSITORY_NAMES:
            c.publisher = c.publisher or seg_n
            continue
        if _REPORT_TYPE_RE.search(seg_n) and len(seg_n.split()) <= 6:
            c.report_type = seg_n
            continue
        m = _PLACE_PUB_RE.match(seg_n)
        if m and len(m.group("place").split()) <= 3:
            c.place, c.publisher = m.group("place").strip(), m.group("pub").strip()
            continue
        m = re.match(r"^(?P<name>[^\W\d_][^;:]*?[^\W\d_.,])\.?,?\s+(?P<year>(?:1[5-9]|20)\d{2})[a-z]?$", seg_n)
        if m and not c.container and c.year is None and len(m.group("name").split()) <= 12:
            c.container = m.group("name")          # online-first: "mSystems 2026"
            _set_year(c, int(m.group("year")))
            continue
        unassigned.append(seg_n)
    if unassigned:
        if not c.container:
            c.container = unassigned.pop(0)
        c.extra_segments = unassigned
    if expect_book_title:
        c.warnings.append("'In:' segment without a following book title")

    # --- kind, embedded versions, sanity checks ----------------------------------------------
    embedded = "" if c.version else _embedded_version(c.title_core)
    c.kind = classify(c, journal=detail_idx is not None, embedded_version=embedded)
    if embedded and c.kind in ("software", "dataset", "webpage", "report", "repository-item"):
        c.version = embedded
    if not c.title:
        c.warnings.append("could not identify a title")
    if not c.authors and c.kind not in ("webpage",):
        c.warnings.append("no authors parsed")
    if c.year is None and c.kind in ("journal-article", "book-chapter", "book", "preprint"):
        c.warnings.append("no publication year parsed")
    return c


def _month(name: str) -> int | None:
    from .text import MONTHS
    return MONTHS.get(name.lower().rstrip("."))


def _set_year(c: Citation, year: int | None) -> None:
    if year is None:
        return
    if c.year is None:
        c.year = year
    elif c.year != year:
        c.warnings.append(f"several years in citation ({c.year}, {year}); kept {c.year}")


def _embedded_version(title: str) -> str:
    for rx in _EMBEDDED_VERSION_RES:
        m = rx.search(title or "")
        if m:
            return m.group("ver")
    return ""


def _is_preprint_venue(name: str) -> bool:
    low = (name or "").lower()
    return any(low.startswith(p) for p in PREPRINT_SERVERS) or "preprint" in low


def classify(c: Citation, journal: bool, embedded_version: str = "") -> str:
    """Best guess of the kind of work from the citation alone (providers may refine it)."""
    if c.book_title or (c.editors and c.series):
        return "book-chapter"
    if journal:
        return "preprint" if _is_preprint_venue(c.container) else "journal-article"
    if c.report_type:
        rt = c.report_type.lower()
        if "preprint" in rt:
            return "preprint"
        if "thesis" in rt or "dissertation" in rt:
            return "thesis"
        return "report"
    if c.descriptor and _SOFTWARE_DESCRIPTORS.search(c.descriptor):
        return "software"
    if c.github:
        return "webpage" if c.github["kind"] == "file" else "software"
    prefix = c.doi.split("/", 1)[0] if c.doi else ""
    repository = (c.publisher or c.container or "").lower() in REPOSITORY_NAMES
    if prefix in DATACITE_PREFIXES or repository or c.version or c.medium or embedded_version:
        if _DATA_WORDS.search(c.title_core) and not _SOFTWARE_WORDS.search(c.title_core):
            return "dataset"
        if c.version or c.medium or embedded_version or _SOFTWARE_WORDS.search(c.title_core):
            return "software"
        return "repository-item"
    if c.doi and c.container and c.year and c.authors and not c.url:
        return "preprint" if _is_preprint_venue(c.container) else "journal-article"
    if c.url:
        return "webpage"
    return "unknown"


def citation_to_record(c: Citation) -> Record:
    """Build a record purely from the citation text (the 'locally constructed fallback')."""
    ris_type = KIND_TO_RIS.get(c.kind, "GEN")
    if ris_type == "GEN" and c.url and not c.doi:
        ris_type = "ELEC"
    authors, editors = list(c.authors), list(c.editors)
    if c.authors_are_editors and ris_type in ("BOOK", "CHAP", "JOUR", "CONF", "GEN"):
        authors, editors = [], list(c.authors)
    date = c.date or (c.updated_date if ris_type == "ELEC" and c.year is None else "")
    year = c.year or (int(date[:4]) if date else None)
    rec = Record(
        provider="citation", method="citation-text", ris_type=ris_type, source_type=c.kind,
        title=c.title, authors=authors, editors=editors, year=year, date=date,
        container=c.book_title if ris_type == "CHAP" else c.container,
        series=c.series, series_volume=c.series_volume, conference=c.conference,
        volume=c.volume, issue=c.issue, first_page=c.first_page, last_page=c.last_page,
        publisher=c.publisher, place=c.place, doi=c.doi, url=c.url or c.doi_url or "",
        version=c.version, report_type=c.report_type, access_date=c.access_date,
    )
    if ris_type == "JOUR" and c.container:
        rec.container_abbrev = c.container
    rec.field_sources = {k: "citation" for k in ("title", "authors", "year", "container", "volume", "issue",
                                                 "pages", "doi", "url", "version", "publisher")}
    if c.updated_date:
        rec.extra["updated_date"] = c.updated_date
    return rec
