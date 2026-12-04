"""Common provider plumbing: JSON fetching with uniform status handling and audit logging."""
from __future__ import annotations

import re
from urllib.parse import quote

from ..http import HttpClient, ProviderUnavailable
from ..models import Attempt, Citation, Person, Record
from ..text import clean_text, norm_key, split_display_name


def quote_doi(doi: str) -> str:
    return quote(doi, safe="/")


def first(value, default=""):
    if isinstance(value, list):
        return value[0] if value else default
    return value if value is not None else default


def version_key(v: str) -> str:
    """'v1.8.1' / 'AGAT-v1.4.1' / 'funannotate v1.8.17' / '0.14.0' -> comparable core version."""
    m = re.search(r"\d+(?:[.\-_]\d+)*(?:[a-z]+\d*)?", (v or "").lower())
    if not m:
        return (v or "").strip().lower()
    core = m.group(0).replace("_", ".")
    while re.search(r"\.0$", core) and core.count(".") > 1:
        core = core[:-2]
    return core


def person_from_name(name: str, organisation: bool = False) -> Person:
    name = clean_text(name)
    if organisation or not name:
        return Person(literal=name)
    family, given = split_display_name(name)
    return Person(family=family, given=given) if given else Person(literal=name)


class Provider:
    name = "base"

    def __init__(self, client: HttpClient, settings: dict | None = None):
        self.client = client
        self.settings = settings or {}

    @property
    def available(self) -> bool:
        return not self.client.is_disabled(self.name)

    def _log(self, log: list, action: str, query: str, status: str, http_status=None, detail: str = "") -> None:
        log.append(Attempt(self.name, action, query[:300], status, http_status, detail[:300]))

    def _get_json(self, url: str, params: dict | None, log: list, action: str, query: str, *,
                  bucket: str | None = None, headers: dict | None = None, auth_hint: str = "",
                  rate_hint: str = ""):
        """Return (http_status, parsed_json_or_None). Never raises."""
        try:
            resp = self.client.get(url, params, provider=self.name, bucket=bucket, headers=headers)
        except ProviderUnavailable as exc:
            self._log(log, action, query, "unavailable", None, str(exc))
            return None, None
        if resp.status in (404, 410):
            self._log(log, action, query, "not_found", resp.status)
            return resp.status, None
        if resp.status in (401, 403):
            remaining = resp.headers.get("X-RateLimit-Remaining") or resp.headers.get("x-ratelimit-remaining")
            if remaining == "0":
                reason = "rate limit exhausted" + rate_hint
            else:
                reason = "access refused" + auth_hint
            self.client.disable(self.name, f"HTTP {resp.status} ({reason})")
            self._log(log, action, query, "unavailable", resp.status, reason)
            return resp.status, None
        if not resp.ok:
            self._log(log, action, query, "error", resp.status, resp.text[:200])
            return resp.status, None
        try:
            return resp.status, resp.json()
        except ValueError:
            self._log(log, action, query, "error", resp.status, "response is not valid JSON")
            return resp.status, None


def search_query(c: Citation) -> str:
    """Compact bibliographic query: title, first author family name, year, container."""
    parts = [c.title_core or c.title]
    person = next((a for a in c.authors if not a.is_org), None)
    if person:
        parts.append(person.family)
    if c.year:
        parts.append(str(c.year))
    if c.container and c.kind in ("journal-article", "preprint"):
        parts.append(c.container)
    q = " ".join(p for p in parts if p)
    if not (c.title_core or c.title):
        q = re.sub(r"https?://\S+", " ", c.raw)
    return re.sub(r"\s+", " ", q).strip()[:400]


_COVERAGE_STOP = {"a", "an", "the", "of", "and", "for", "to", "in", "on", "with", "by", "at", "from", "or"}


def title_token_coverage(title: str, tokens: set[str]) -> float | None:
    """Share of the cited title's content words that occur in the page text (None if no title)."""
    words = {w for w in norm_key(title).split() if w not in _COVERAGE_STOP and (len(w) > 1 or w.isdigit())}
    if not words:
        return None
    return len(words & tokens) / len(words)
