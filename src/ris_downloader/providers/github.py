"""GitHub REST API for repository references, plus raw file access for documents hosted on GitHub.

Release tags identify software versions. The repository creation date is recorded for the audit
only and is never used as a publication date.
"""
from __future__ import annotations

import os
import re

import yaml

from ..http import ProviderUnavailable
from ..models import Citation, Person, Record
from ..text import clean_text, date_from_iso, norm_key
from .base import Provider, title_token_coverage, version_key

TOKEN_HINT = "; unauthenticated GitHub allows 60 requests/hour: set GITHUB_TOKEN to raise it"


def dead_record(provider: str, method: str, url: str, status: int) -> Record:
    return Record(provider=provider, method=method, url=url, extra={"http_status": status, "dead": True})


class GitHubProvider(Provider):
    name = "github"
    API = "https://api.github.com"
    RAW = "https://raw.githubusercontent.com"

    def __init__(self, client, settings=None, token: str = ""):
        super().__init__(client, settings)
        token = token or os.environ.get("GITHUB_TOKEN") or ""
        self.headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.max_pages = int((settings or {}).get("max_release_pages", 3))

    def _api(self, path: str, log: list, action: str, query: str, params: dict | None = None):
        return self._get_json(f"{self.API}{path}", params, log, action, query, bucket="github",
                              headers=self.headers, rate_hint=TOKEN_HINT,
                              auth_hint="" if "Authorization" not in self.headers else "; check GITHUB_TOKEN")

    def _raw(self, path: str, log: list, action: str):
        url = f"{self.RAW}/{path}"
        try:
            return self.client.get(url, provider=self.name, bucket="raw.githubusercontent.com", page=True)
        except ProviderUnavailable as exc:
            self._log(log, action, url, "unavailable", None, str(exc))
            return None

    # ------------------------------------------------------------------ entry point
    def lookup(self, c: Citation, log: list) -> Record | None:
        gh = c.github or {}
        if not gh:
            return None
        if gh.get("kind") == "file":
            return self._file(gh, c, log)
        owner, repo_name = gh["owner"], gh["repo"]
        status, repo = self._api(f"/repos/{owner}/{repo_name}", log, "repository", f"{owner}/{repo_name}")
        if status in (404, 410):
            return dead_record(self.name, "repository-api", gh["url"], status)
        if not isinstance(repo, dict) or not repo.get("full_name"):
            return None
        full = repo["full_name"]
        self._log(log, "repository", full, "found", status, clean_text(repo.get("description") or "")[:120])
        owner_info = repo.get("owner") or {}
        _, user = self._api(f"/users/{owner_info.get('login', owner)}", log, "owner", owner_info.get("login", owner))
        owner_name = clean_text((user or {}).get("name") or "") if isinstance(user, dict) else ""

        wanted = c.version or (gh.get("ref") if gh.get("kind") in ("tree", "release") else "")
        release, version_source = (self._find_release(full, wanted, log) if wanted else (None, ""))
        cff = self._citation_cff(full, repo.get("default_branch") or "HEAD", log)

        desc = clean_text(repo.get("description") or "")
        year, date = (date_from_iso(release.get("published_at", "")) if release else (None, ""))
        rec = Record(
            provider="github", method="repository-api", ris_type="COMP", source_type="repository",
            title=f"{repo.get('name', repo_name)}: {desc}" if desc else repo.get("name", repo_name),
            authors=cff.get("authors", []), year=year, date=date, other_years=[year] if year else [],
            publisher="GitHub", url=clean_text(repo.get("html_url") or gh["url"]),
            version=release.get("tag_name", "") if release else "", abstract=desc,
        )
        rec.extra.update({
            "http_status": 200, "repo_full_name": full, "repo_name": repo.get("name", repo_name),
            "renamed": full.lower() != f"{owner}/{repo_name}".lower(),
            "owner_login": owner_info.get("login", owner), "owner_type": owner_info.get("type", ""),
            "owner_name": owner_name, "created_at": repo.get("created_at", ""), "pushed_at": repo.get("pushed_at", ""),
            "archived": bool(repo.get("archived")), "homepage": repo.get("homepage") or "",
            "license": ((repo.get("license") or {}).get("spdx_id") or ""),
            "version_requested": wanted, "version_found": bool(release), "version_source": version_source,
            "release": {k: release.get(k, "") for k in ("tag_name", "name", "published_at", "html_url")} if release else {},
            "citation_cff": {k: v for k, v in cff.items() if k != "authors"},
        })
        rec.field_sources.update({"date": f"GitHub {version_source} date" if release else "",
                                  "authors": "CITATION.cff" if cff.get("authors") else ""})
        return rec

    def _find_release(self, full: str, wanted: str, log: list) -> tuple[dict | None, str]:
        target = version_key(wanted)
        for page in range(1, self.max_pages + 1):
            _, releases = self._api(f"/repos/{full}/releases", log, "releases", full, {"per_page": 100, "page": page})
            if not isinstance(releases, list):
                break
            for rel in releases:
                if rel.get("draft"):
                    continue
                if target in (version_key(rel.get("tag_name", "")), version_key(rel.get("name") or "")):
                    self._log(log, "releases", f"{full}@{wanted}", "found", 200, rel.get("tag_name", ""))
                    return rel, "release"
            if len(releases) < 100:
                break
        for page in range(1, self.max_pages + 1):
            _, tags = self._api(f"/repos/{full}/tags", log, "tags", full, {"per_page": 100, "page": page})
            if not isinstance(tags, list):
                break
            tag = next((t for t in tags if version_key(t.get("name", "")) == target), None)
            if tag:
                sha = (tag.get("commit") or {}).get("sha", "")
                _, commit = self._api(f"/repos/{full}/commits/{sha}", log, "tag-commit", sha) if sha else (None, None)
                when = (((commit or {}).get("commit") or {}).get("committer") or {}).get("date", "") \
                    if isinstance(commit, dict) else ""
                self._log(log, "tags", f"{full}@{wanted}", "found", 200, tag.get("name", ""))
                return {"tag_name": tag.get("name", ""), "name": tag.get("name", ""), "published_at": when,
                        "html_url": f"https://github.com/{full}/releases/tag/{tag.get('name', '')}"}, "tag"
            if len(tags) < 100:
                break
        self._log(log, "releases", f"{full}@{wanted}", "no_match", 200, "cited version not among releases/tags")
        return None, ""

    def _citation_cff(self, full: str, branch: str, log: list) -> dict:
        resp = self._raw(f"{full}/{branch}/CITATION.cff", log, "citation-cff")
        if resp is None or resp.status != 200:
            return {}
        try:
            data = yaml.safe_load(resp.text) or {}
        except yaml.YAMLError:
            self._log(log, "citation-cff", full, "error", 200, "CITATION.cff is not valid YAML")
            return {}
        if not isinstance(data, dict):
            return {}
        authors = []
        for a in data.get("authors") or []:
            if not isinstance(a, dict):
                continue
            if a.get("family-names"):
                authors.append(Person(family=clean_text(a["family-names"]), given=clean_text(a.get("given-names", ""))))
            elif a.get("name"):
                authors.append(Person(literal=clean_text(a["name"])))
        self._log(log, "citation-cff", full, "found", 200, clean_text(data.get("title", ""))[:100])
        return {"authors": authors, "title": clean_text(data.get("title", "")),
                "version": clean_text(str(data.get("version", "") or "")),
                "date_released": str(data.get("date-released", "") or ""), "doi": clean_text(data.get("doi", ""))}

    def _file(self, gh: dict, c: Citation, log: list) -> Record | None:
        path = f"{gh['owner']}/{gh['repo']}/{gh['ref']}/{gh['path']}"
        resp = self._raw(path, log, "file")
        if resp is None:
            return None
        if resp.status in (404, 410):
            self._log(log, "file", path, "not_found", resp.status)
            return dead_record(self.name, "repository-file", gh["url"], resp.status)
        if not resp.ok:
            self._log(log, "file", path, "error", resp.status)
            return None
        text = resp.text
        headings = [clean_text(h) for h in re.findall(r"^\s{0,3}#{1,3}\s+(.+?)\s*#*\s*$", text, re.M)[:5]]
        if not headings:
            headings = [clean_text(t) for t in re.findall(r"^(\S.{2,120})\n[=\-~]{3,}\s*$", text, re.M)[:5]]
        coverage = title_token_coverage(c.title_core or c.title, set(norm_key(text[:200000]).split()))
        version_in_text = bool(c.version and re.search(
            rf"\bversion\b\W{{0,3}}v?{re.escape(c.version)}\b", text, re.I))
        self._log(log, "file", path, "found", resp.status, headings[0] if headings else "(no heading)")
        rec = Record(provider="github", method="repository-file", ris_type="ELEC", source_type="file",
                     title=headings[0] if headings else "", url=gh["url"])
        rec.extra.update({"http_status": resp.status, "headings": headings, "raw_url": f"{self.RAW}/{path}",
                          "version_in_text": version_in_text})
        if coverage is not None:
            rec.extra["title_token_coverage"] = round(coverage, 3)
        return rec
