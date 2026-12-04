"""Metadata from ordinary web pages: citation_* tags, Dublin Core, Open Graph, JSON-LD, <title>, <h1>."""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ..http import ProviderUnavailable
from ..models import Record
from ..text import clean_doi, clean_text, date_from_iso, find_dates, norm_key
from .base import Provider, person_from_name, title_token_coverage
from .github import dead_record

JSONLD_TYPES = {"article", "webpage", "techarticle", "scholarlyarticle", "softwareapplication", "softwaresourcecode",
                "dataset", "report", "creativework", "blogposting", "newsarticle", "website", "aboutpage", "faqpage"}


def _meta(soup: BeautifulSoup, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for tag in soup.find_all("meta"):
        key = (tag.get("name") or tag.get("property") or tag.get("itemprop") or "").lower()
        if key in wanted and tag.get("content"):
            value = clean_text(tag["content"])
            if value:
                return value
    return ""


def _meta_all(soup: BeautifulSoup, *names: str) -> list[str]:
    wanted = {n.lower() for n in names}
    out = []
    for tag in soup.find_all("meta"):
        key = (tag.get("name") or tag.get("property") or "").lower()
        if key in wanted and tag.get("content"):
            out.append(clean_text(tag["content"]))
    return [x for x in out if x]


def _jsonld(soup: BeautifulSoup) -> list[dict]:
    objects: list[dict] = []
    for script in soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop(0)
            if not isinstance(obj, dict):
                continue
            stack.extend(obj.get("@graph") or [])
            types = obj.get("@type")
            types = [types] if isinstance(types, str) else (types or [])
            if any(str(t).lower() in JSONLD_TYPES for t in types):
                objects.append(obj)
    return objects


def extract_html_metadata(html: str, base_url: str = "") -> dict:
    soup = BeautifulSoup(html, "html.parser")
    ld = _jsonld(soup)

    def ld_value(*keys):
        for obj in ld:
            for k in keys:
                v = obj.get(k)
                if isinstance(v, dict):
                    v = v.get("name") or v.get("@value")
                if isinstance(v, str) and v.strip():
                    return clean_text(v)
        return ""

    ld_authors = []
    for obj in ld:
        au = obj.get("author") or obj.get("creator")
        for a in (au if isinstance(au, list) else [au] if au else []):
            name = a.get("name") if isinstance(a, dict) else a
            if isinstance(name, str) and name.strip():
                ld_authors.append((clean_text(name), isinstance(a, dict) and a.get("@type") == "Organization"))
    h1 = soup.find("h1")
    canonical = soup.find("link", rel=lambda v: v and "canonical" in (v if isinstance(v, list) else [v]))
    title_tag = soup.title.get_text(" ", strip=True) if soup.title else ""
    doi = clean_doi(_meta(soup, "citation_doi", "prism.doi", "bepress_citation_doi")) or \
        clean_doi(next((x for x in _meta_all(soup, "dc.identifier", "dcterms.identifier") if "10." in x), ""))
    return {
        "citation_title": _meta(soup, "citation_title", "dc.title", "dcterms.title", "eprints.title"),
        "og_title": _meta(soup, "og:title", "twitter:title"),
        "ld_title": ld_value("headline", "name"),
        "page_title": clean_text(title_tag),
        "h1": clean_text(h1.get_text(" ", strip=True)) if h1 else "",
        "site_name": _meta(soup, "og:site_name", "application-name") or ld_value("publisher"),
        "authors": _meta_all(soup, "citation_author", "dc.creator", "dcterms.creator") or
        [a for a, _ in ld_authors] or _meta_all(soup, "author", "article:author"),
        "published": _meta(soup, "citation_publication_date", "citation_date", "citation_online_date", "dc.date",
                           "dcterms.issued", "dcterms.date", "article:published_time", "datepublished")
        or ld_value("datePublished"),
        "modified": _meta(soup, "article:modified_time", "og:updated_time", "dcterms.modified", "last-modified",
                          "datemodified") or ld_value("dateModified"),
        "description": _meta(soup, "citation_abstract", "description", "og:description", "dc.description",
                             "twitter:description"),
        "canonical": urljoin(base_url, canonical.get("href")) if canonical and canonical.get("href") else
        _meta(soup, "og:url"),
        "doi": doi,
        "version": ld_value("softwareVersion", "version"),
        "text_tokens": set(norm_key(" ".join(
            t.get_text(" ", strip=True) for t in [soup.body or soup] if t)[:200000]).split()),
    }


def _date(value: str) -> tuple[int | None, str]:
    year, date = date_from_iso(value)
    if year:
        return year, date
    dates = find_dates(value or "")
    if dates and dates[0].year:
        return dates[0].year, dates[0].ris()
    return None, ""


class WebsiteProvider(Provider):
    name = "website"
    ACCEPT = "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.8,*/*;q=0.5"

    def fetch(self, url: str, log: list, expected_title: str = "") -> Record | None:
        try:
            allowed = self.client.allowed_by_robots(url, provider=self.name)
        except ProviderUnavailable as exc:
            self._log(log, "page", url, "unavailable", None, f"robots.txt: {exc}")
            return None
        if not allowed:
            self._log(log, "page", url, "blocked", None, "disallowed by robots.txt")
            return None
        host = urlsplit(url).hostname or "default"
        try:
            resp = self.client.get(url, provider=self.name, bucket=host, page=True, headers={"Accept": self.ACCEPT})
        except ProviderUnavailable as exc:
            self._log(log, "page", url, "unavailable", None, str(exc))
            return None
        if resp.status in (404, 410):
            self._log(log, "page", url, "not_found", resp.status, "page does not exist (dead link)")
            return dead_record(self.name, "page-metadata", url, resp.status)
        if resp.status in (401, 402, 403, 451) or not resp.ok:
            self._log(log, "page", url, "blocked" if resp.status in (401, 402, 403, 451) else "error", resp.status,
                      "the site refused automated access" if resp.status in (401, 403) else "")
            return None
        ctype = (resp.headers.get("content-type") or resp.headers.get("Content-Type") or "").lower()
        rec = Record(provider="website", method="page-metadata", ris_type="ELEC", source_type="webpage", url=url)
        rec.extra.update({"http_status": resp.status, "final_url": resp.url, "content_type": ctype})
        if "html" not in ctype and "xml" not in ctype:
            self._log(log, "page", url, "found", resp.status, f"non-HTML content ({ctype or 'unknown type'})")
            return rec
        meta = extract_html_metadata(resp.text, resp.url)
        rec.title = meta["citation_title"] or meta["og_title"] or meta["ld_title"] or meta["page_title"] or meta["h1"]
        rec.authors = [person_from_name(a) for a in meta["authors"][:20]]
        rec.year, rec.date = _date(meta["published"])
        rec.other_years = [rec.year] if rec.year else []
        rec.container = meta["site_name"]
        rec.abstract = meta["description"]
        rec.version = meta["version"]
        if meta["doi"]:
            rec.extra["doi_in_page"] = meta["doi"]
        rec.extra.update({k: meta[k] for k in ("citation_title", "og_title", "ld_title", "page_title", "h1",
                                               "canonical", "published", "modified", "site_name")})
        coverage = title_token_coverage(expected_title, meta["text_tokens"] | set(norm_key(rec.title).split()))
        if coverage is not None:
            rec.extra["title_token_coverage"] = round(coverage, 3)
        mod_year, mod_date = _date(meta["modified"])
        if mod_date:
            rec.extra["modified_date"] = mod_date
        self._log(log, "page", url, "found", resp.status, rec.title[:120] or "(no title)")
        return rec
