"""Text normalisation and low-level extraction helpers (DOIs, URLs, dates, pages, names)."""
from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

# --------------------------------------------------------------------------- markup / whitespace

_INLINE_TAG_RE = re.compile(
    r"</?(?:i|b|em|strong|sub|sup|span|u|sc|scp|small|tt|font|"
    r"mml:[\w-]+|jats:(?:italic|bold|sub|sup|sc|underline|monospace|named-content|inline-formula))\b[^>]*>",
    re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_QUOTES = {ord("’"): "'", ord("‘"): "'", ord("ʼ"): "'", ord("“"): '"', ord("”"): '"'}


def clean_text(value) -> str:
    """Unescape entities, drop markup (HTML, JATS, MathML), collapse whitespace, NFC-normalise."""
    if value is None:
        return ""
    s = str(value)
    if "<" in s:
        s = _INLINE_TAG_RE.sub("", s)
        s = _TAG_RE.sub(" ", s)
    s = html.unescape(s).replace(" ", " ").replace("​", "")
    s = _WS_RE.sub(" ", s).strip()
    return unicodedata.normalize("NFC", s)


def clean_abstract(value) -> str:
    """Crossref/Europe PMC abstracts: drop the 'Abstract' heading element, keep paragraphs as text."""
    if not value:
        return ""
    s = re.sub(r"<jats:title>.*?</jats:title>", " ", str(value), flags=re.S | re.I)
    s = re.sub(r"<title>.*?</title>", " ", s, flags=re.S | re.I)
    s = clean_text(s)
    return re.sub(r"^(?:abstract|summary)[:.\s]+", "", s, flags=re.I).strip()


def normalize_dashes(s: str) -> str:
    return s.translate(_DASHES)


def single_line(value) -> str:
    """Make a value safe for one RIS line."""
    return _WS_RE.sub(" ", str(value or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")).strip()


# --------------------------------------------------------------------------- comparison keys

_SPECIAL_LETTERS = str.maketrans({
    "ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ß": "ss", "ł": "l", "Ł": "L",
    "đ": "d", "Đ": "D", "ı": "i", "þ": "th", "Þ": "Th", "ð": "d",
})


def strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.translate(_SPECIAL_LETTERS))
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def norm_key(s: str) -> str:
    """Key for fuzzy title comparison: accents/case/punctuation removed, '&' -> 'and'."""
    s = strip_accents(clean_text(s)).casefold()
    s = s.translate(_QUOTES)
    s = re.sub(r"(?<=\w)'(?=\w)", "", s)          # possessives / O'Leary
    s = s.replace("&", " and ")
    s = re.sub(r"[^0-9a-z]+", " ", s)
    return _WS_RE.sub(" ", s).strip()


def name_key(s: str) -> str:
    """Key for person/organisation names: letters only, no accents/case."""
    return re.sub(r"[^a-z0-9]", "", strip_accents(clean_text(s)).casefold())


def numbers_in(s: str) -> set[str]:
    """Numeric tokens in a title ('Ensembl 2025' -> {'2025'}); different numbers flag different works."""
    return {n.lstrip("0") or "0" for n in re.findall(r"\d+", norm_key(s))}


# --------------------------------------------------------------------------- DOI / URL

DOI_FIND_RE = re.compile(r"10\.\d{4,9}/\S+")
URL_FIND_RE = re.compile(r"(?:https?://|\bwww\.)[^\s<>\"]+", re.I)
DOI_HOST_RE = re.compile(r"^(?:https?://)?(?:dx\.)?doi\.org/", re.I)


def _trim_trailing(s: str) -> str:
    while s and s[-1] in ".,;:'\"":
        s = s[:-1]
    for opener, closer in (("(", ")"), ("[", "]"), ("<", ">")):
        while s.endswith(closer) and s.count(opener) < s.count(closer):
            s = s[:-1]
            while s and s[-1] in ".,;:":
                s = s[:-1]
    return s


def clean_doi(raw: str) -> str:
    """Return the bare DOI ('10.xxxx/...') from a DOI, doi: string or resolver URL; '' if none."""
    if not raw:
        return ""
    s = unquote(str(raw).strip())
    s = DOI_HOST_RE.sub("", s)
    s = re.sub(r"^doi:\s*", "", s, flags=re.I)
    m = DOI_FIND_RE.search(s)
    return _trim_trailing(m.group(0)) if m else ""


def doi_key(doi: str) -> str:
    return clean_doi(doi).lower()


def is_doi_url(url: str) -> bool:
    return bool(DOI_HOST_RE.match(url or ""))


def extract_urls(text: str) -> list[str]:
    urls = []
    for m in URL_FIND_RE.finditer(text or ""):
        u = _trim_trailing(m.group(0))
        if u.lower().startswith("www."):
            u = "https://" + u
        if u and u not in urls:
            urls.append(u)
    return urls


def url_key(url: str) -> str:
    """Comparison key for URLs: scheme-, www-, case- and trailing-slash-insensitive."""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    path = parts.path.rstrip("/")
    return f"{host}{path}" + (f"?{parts.query}" if parts.query else "")


# --------------------------------------------------------------------------- pages

def split_pages(pages: str) -> tuple[str, str]:
    """'D733–45' -> ('D733', 'D745'); 'e1003118' -> ('e1003118', ''); 'p. 336-43' -> ('336', '343')."""
    s = normalize_dashes(clean_text(pages))
    s = re.sub(r"^(?:pp?\.?\s*)", "", s, flags=re.I).strip()
    if not s:
        return "", ""
    parts = re.split(r"\s*-+\s*", s, maxsplit=1)
    first = parts[0].strip()
    if len(parts) == 1 or not parts[1].strip():
        return first, ""
    return first, expand_end_page(first, parts[1].strip())


def expand_end_page(first: str, last: str) -> str:
    """Expand abbreviated end pages: ('12523','33') -> '12533', ('i337','46') -> 'i346'."""
    mf = re.fullmatch(r"([A-Za-z]*)(\d+)([A-Za-z]*)", first)
    ml = re.fullmatch(r"([A-Za-z]*)(\d+)([A-Za-z]*)", last)
    if not mf or not ml:
        return last
    pre_f, num_f, _ = mf.groups()
    pre_l, num_l, suf_l = ml.groups()
    if pre_l and pre_l.lower() != pre_f.lower():
        return last
    if len(num_l) < len(num_f):
        expanded = num_f[: len(num_f) - len(num_l)] + num_l
        if int(expanded) < int(num_f):
            return last
        num_l = expanded
    return f"{pre_l or pre_f}{num_l}{suf_l}"


def page_key(p: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (p or "").lower())


# --------------------------------------------------------------------------- dates

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MON = r"(?P<mon>[A-Za-z]{3,9})\.?"
_DATE_RES = [
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b"),
    re.compile(rf"\b(?P<d>\d{{1,2}})\s+{_MON},?\s+(?P<y>\d{{4}})\b"),
    re.compile(rf"\b{_MON}\s+(?P<d>\d{{1,2}}),?\s+(?P<y>\d{{4}})\b"),
    re.compile(rf"\b(?P<y>\d{{4}})\s+{_MON}\s+(?P<d>\d{{1,2}})\b"),
    re.compile(rf"\b{_MON}\s+(?P<y>\d{{4}})\b"),
    re.compile(rf"\b(?P<d>\d{{1,2}})\s+{_MON}(?!\w)"),
    re.compile(r"\b(?P<y>(?:19|20)\d{2})\b"),
]


@dataclass(frozen=True)
class PartialDate:
    year: int | None
    month: int | None = None
    day: int | None = None
    start: int = 0
    end: int = 0

    def ris(self) -> str:
        """RIS date form YYYY/MM/DD (shorter when month/day unknown)."""
        if not self.year:
            return ""
        out = f"{self.year:04d}"
        if self.month:
            out += f"/{self.month:02d}"
            if self.day:
                out += f"/{self.day:02d}"
        return out


def find_dates(text: str) -> list[PartialDate]:
    """All dates in a string, left to right, without overlaps (most specific pattern wins)."""
    found: list[PartialDate] = []
    taken: list[tuple[int, int]] = []
    for rx in _DATE_RES:
        for m in rx.finditer(text or ""):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            g = m.groupdict()
            month = None
            if g.get("mon"):
                month = MONTHS.get(g["mon"].lower())
                if not month:
                    continue
            elif g.get("m"):
                month = int(g["m"])
                if not 1 <= month <= 12:
                    continue
            day = int(g["d"]) if g.get("d") else None
            if day is not None and not 1 <= day <= 31:
                continue
            year = int(g["y"]) if g.get("y") else None
            found.append(PartialDate(year, month, day, m.start(), m.end()))
            taken.append((m.start(), m.end()))
    found.sort(key=lambda d: d.start)
    return found


def parse_date_phrase(text: str) -> tuple[PartialDate | None, PartialDate | None]:
    """Return (first, last) dates of a phrase; a year-less first date borrows the last date's year.

    'Used 20 Aug to 1 Dec 2026' -> (2026-08-20, 2026-12-01); '10 Nov 2026' -> (same, same).
    """
    dates = [d for d in find_dates(text) if d.year or d.month]
    if not dates:
        return None, None
    first, last = dates[0], dates[-1]
    if last.year is None:
        return None, None
    if first.year is None:
        year = last.year if (first.month or 0) <= (last.month or 12) else last.year - 1
        first = PartialDate(year, first.month, first.day, first.start, first.end)
    return first, last


def date_from_parts(parts) -> tuple[int | None, str]:
    """Crossref-style [[YYYY, MM, DD]] -> (year, 'YYYY/MM/DD')."""
    try:
        p = list(parts[0]) if parts and isinstance(parts[0], (list, tuple)) else list(parts or [])
    except (TypeError, IndexError):
        return None, ""
    p = [int(x) for x in p if x not in (None, "")]
    if not p or not p[0]:
        return None, ""
    return p[0], PartialDate(*(p + [None, None])[:3]).ris()


def date_from_iso(value: str) -> tuple[int | None, str]:
    """'2024-09-23T10:00:00Z' / '2024-09' / '2024' -> (2024, '2024/09/23')."""
    m = re.match(r"^\s*(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", str(value or ""))
    if not m:
        return None, ""
    y, mo, d = (int(x) if x else None for x in m.groups())
    return y, PartialDate(y, mo, d).ris()


# --------------------------------------------------------------------------- names

_INITIALS_RE = re.compile(r"^(?:[^\W\d_]\.?)(?:-?[^\W\d_]\.?){0,3}$")


def is_initials(token: str) -> bool:
    """'LD', 'K-H', 'PJA', 'J.' are initials; 'Team', 'PyCQA', 'Lee' are not."""
    t = token.strip()
    if not t or not _INITIALS_RE.match(t):
        return False
    letters = [ch for ch in t if ch.isalpha()]
    return 0 < len(letters) <= 4 and all(ch.isupper() for ch in letters)


def initials_to_given(token: str) -> str:
    """'NA' -> 'N. A.'; 'K-H' -> 'K.-H.'; 'J.' -> 'J.'"""
    out = []
    for ch in token.replace(".", "").strip():
        if ch == "-":
            out.append("-")
        elif ch.isalpha():
            if out and out[-1] != "-":
                out.append(" ")
            out.append(ch + ".")
    return "".join(out)


def first_initial(given: str) -> str:
    for ch in given or "":
        if ch.isalpha():
            return strip_accents(ch).upper()
    return ""


_PARTICLES = {"van", "von", "der", "den", "de", "del", "della", "di", "da", "dos", "du", "la", "le",
              "ten", "ter", "bin", "al", "el", "st", "mac"}


def split_display_name(name: str) -> tuple[str, str]:
    """'Nuala A. O'Leary' -> ('O'Leary', 'Nuala A.'); 'Ludwig van Beethoven' -> ('van Beethoven', 'Ludwig')."""
    name = clean_text(name)
    if "," in name:
        fam, _, giv = name.partition(",")
        return fam.strip(), giv.strip()
    toks = name.split()
    if len(toks) <= 1:
        return name, ""
    i = len(toks) - 1
    while i > 1 and toks[i - 1].lower().strip(".") in _PARTICLES:
        i -= 1
    return " ".join(toks[i:]), " ".join(toks[:i])
