"""HTTP access for all providers.

* timeouts on every request
* retries with exponential backoff (+ jitter) for network errors, 429 and 5xx
* ``Retry-After`` honoured (capped)
* per-host / per-bucket minimum request intervals (no concurrency at all)
* circuit breaker: a provider that keeps failing is skipped for the rest of the run,
  so one dead API cannot stall or abort the whole bibliography
* on-disk response cache (200/404/410 only) so DOIs and titles are never fetched twice
* robots.txt checks for ordinary web pages
* every attempt is logged, with API keys and e-mail addresses redacted
"""
from __future__ import annotations

import email.utils
import hashlib
import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib import robotparser
from urllib.parse import urlsplit

import requests

log = logging.getLogger(__name__)

SECRET_PARAMS = ("api_key", "mailto", "email", "access_token", "token", "key")
_SECRET_RE = re.compile(r"\b((?:%s)=)[^&\s'\")]+" % "|".join(SECRET_PARAMS), re.I)


class ProviderUnavailable(Exception):
    """The provider could not be reached or refused service; the reference may be retried later."""


def short_error(exc: Exception) -> str:
    """One-line description of a requests exception (the full text goes to the log file)."""
    text = redact(str(exc))
    m = re.search(r"(Tunnel connection failed: [^'\")]+|Name or service not known|Connection refused|"
                  r"timed out|certificate verify failed|Failed to resolve [^ ]+)", text)
    detail = m.group(1) if m else text[:120]
    return f"{type(exc).__name__}: {detail}"


def redact(url: str) -> str:
    return _SECRET_RE.sub(r"\1***", url or "")


@dataclass
class Response:
    status: int
    url: str
    text: str = ""
    headers: dict = field(default_factory=dict)
    from_cache: bool = False

    def json(self):
        return json.loads(self.text) if self.text else None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class ResponseCache:
    """JSON files keyed by a hash of the request URL (secrets stripped)."""

    CACHEABLE = (200, 404, 410)

    def __init__(self, directory: Path | None, ttl_days: float = 30, negative_ttl_hours: float = 24,
                 enabled: bool = True, refresh: bool = False):
        self.directory = Path(directory) if directory else None
        self.ttl = ttl_days * 86400
        self.negative_ttl = negative_ttl_hours * 3600
        self.enabled = enabled and self.directory is not None
        self.refresh = refresh
        if self.enabled:
            self.directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(url: str) -> str:
        return hashlib.sha256(_SECRET_RE.sub(r"\1", url).encode("utf-8")).hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json"

    def get(self, url: str) -> Response | None:
        if not self.enabled or self.refresh:
            return None
        p = self._path(self.key(url))
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        age = time.time() - data.get("fetched_at", 0)
        limit = self.ttl if data.get("status") == 200 else self.negative_ttl
        if age > limit:
            return None
        return Response(status=data["status"], url=data.get("final_url", url), text=data.get("text", ""),
                        headers=data.get("headers", {}), from_cache=True)

    def put(self, url: str, resp: Response) -> None:
        if not self.enabled or resp.status not in self.CACHEABLE:
            return
        p = self._path(self.key(url))
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {"url": redact(url), "final_url": resp.url, "status": resp.status, "text": resp.text,
                   "headers": resp.headers, "fetched_at": time.time()}
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)


@dataclass
class ProviderStats:
    requests: int = 0
    cache_hits: int = 0
    failures: int = 0
    consecutive_failures: int = 0
    disabled_reason: str = ""


class HttpClient:
    RETRY_STATUSES = {429, 500, 502, 503, 504}

    def __init__(self, settings: dict, cache: ResponseCache, user_agent: str, *, offline: bool = False,
                 session: requests.Session | None = None, sleep=time.sleep, clock=time.monotonic):
        self.timeout = float(settings.get("timeout_seconds", 20))
        self.max_retries = int(settings.get("max_retries", 3))
        self.backoff_base = float(settings.get("backoff_base_seconds", 1.5))
        self.backoff_max = float(settings.get("backoff_max_seconds", 60))
        self.breaker_threshold = int(settings.get("circuit_breaker_failures", 3))
        self.intervals = {k: float(v) for k, v in (settings.get("min_interval_seconds") or {}).items()}
        self.default_interval = self.intervals.get("default", 1.0)
        self.max_page_bytes = int(settings.get("max_page_bytes", 2_000_000))
        self.respect_robots = bool(settings.get("respect_robots_txt", True))
        self.cache = cache
        self.offline = offline
        self.user_agent = user_agent
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        self.sleep = sleep
        self.clock = clock
        self._last: dict[str, float] = {}
        self.stats: dict[str, ProviderStats] = {}
        self._robots: dict[str, robotparser.RobotFileParser | None] = {}

    # ------------------------------------------------------------------ circuit breaker
    def stat(self, provider: str) -> ProviderStats:
        return self.stats.setdefault(provider, ProviderStats())

    def is_disabled(self, provider: str) -> bool:
        return bool(self.stat(provider).disabled_reason)

    def disable(self, provider: str, reason: str) -> None:
        st = self.stat(provider)
        if not st.disabled_reason:
            st.disabled_reason = reason
            log.warning("%s disabled for the rest of this run: %s", provider, reason)

    def _failure(self, provider: str, reason: str) -> None:
        st = self.stat(provider)
        st.failures += 1
        st.consecutive_failures += 1
        if st.consecutive_failures >= self.breaker_threshold:
            self.disable(provider, f"{st.consecutive_failures} consecutive failures (last: {reason})")

    # ------------------------------------------------------------------ pacing
    def _throttle(self, bucket: str) -> None:
        interval = self.intervals.get(bucket, self.default_interval)
        last = self._last.get(bucket)
        if last is not None:
            wait = interval - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last[bucket] = self.clock()

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(max(retry_after, 0.0), self.backoff_max)
        return min(self.backoff_base * (2 ** attempt) + random.uniform(0, 0.5), self.backoff_max)

    @staticmethod
    def _retry_after(headers) -> float | None:
        value = headers.get("Retry-After") if headers else None
        if not value:
            return None
        try:
            return float(value)
        except ValueError:
            try:
                return max(0.0, email.utils.parsedate_to_datetime(value).timestamp() - time.time())
            except (TypeError, ValueError):
                return None

    # ------------------------------------------------------------------ main entry point
    def get(self, url: str, params: dict | None = None, *, provider: str, bucket: str | None = None,
            headers: dict | None = None, page: bool = False) -> Response:
        """GET with cache, pacing, retries. Raises ProviderUnavailable when the provider cannot answer."""
        full_url = requests.Request("GET", url, params=params).prepare().url
        st = self.stat(provider)
        if st.disabled_reason:
            raise ProviderUnavailable(f"{provider} skipped: {st.disabled_reason}")
        cached = self.cache.get(full_url)
        if cached is not None:
            st.cache_hits += 1
            log.debug("[%s] cache %s -> %s", provider, redact(full_url), cached.status)
            return cached
        if self.offline:
            raise ProviderUnavailable(f"offline mode: {redact(full_url)} not in cache")
        bucket = bucket or (urlsplit(full_url).hostname or "default")
        req_headers = dict(headers or {})
        last_error = ""
        for attempt in range(self.max_retries + 1):
            self._throttle(bucket)
            st.requests += 1
            started = self.clock()
            try:
                resp = self.session.get(full_url, headers=req_headers, timeout=self.timeout,
                                        allow_redirects=True, stream=page)
                text = self._read(resp, page)
            except requests.RequestException as exc:
                last_error = short_error(exc)
                log.info("[%s] GET %s failed (attempt %d/%d): %s", provider, redact(full_url), attempt + 1,
                         self.max_retries + 1, redact(str(exc)))
                # Refused/unresolvable connections rarely recover within seconds: retry them once only.
                hard = isinstance(exc, requests.ConnectionError) and not isinstance(exc, requests.Timeout)
                limit = min(self.max_retries, 1) if hard else self.max_retries
                if attempt < limit and self.stat(provider).consecutive_failures + 1 < self.breaker_threshold:
                    self.sleep(self._backoff(attempt, None))
                    continue
                break
            elapsed = int((self.clock() - started) * 1000)
            log.debug("[%s] GET %s -> %s (%d ms, attempt %d)", provider, redact(full_url), resp.status_code,
                      elapsed, attempt + 1)
            if resp.status_code in self.RETRY_STATUSES:
                retry_after = self._retry_after(resp.headers)
                last_error = f"HTTP {resp.status_code}"
                if retry_after is not None and retry_after > self.backoff_max:
                    last_error += f" (retry after {int(retry_after)} s)"
                    break
                if attempt < self.max_retries:
                    delay = self._backoff(attempt, retry_after)
                    log.info("[%s] HTTP %s for %s; retrying in %.1f s", provider, resp.status_code,
                             redact(full_url), delay)
                    self.sleep(delay)
                    continue
                break
            st.consecutive_failures = 0
            keep = {k: v for k, v in resp.headers.items()
                    if k.lower() in ("content-type", "x-ratelimit-remaining", "x-ratelimit-reset", "link")}
            out = Response(status=resp.status_code, url=resp.url, text=text, headers=keep)
            self.cache.put(full_url, out)
            return out
        self._failure(provider, last_error)
        raise ProviderUnavailable(f"{provider}: {last_error or 'request failed'}")

    def _read(self, resp: requests.Response, page: bool) -> str:
        if not page:
            return resp.text
        chunks, size = [], 0
        for chunk in resp.iter_content(chunk_size=65536):
            chunks.append(chunk)
            size += len(chunk)
            if size >= self.max_page_bytes:
                break
        resp.close()
        raw = b"".join(chunks)[: self.max_page_bytes]
        encoding = resp.encoding if resp.encoding and resp.encoding.lower() != "iso-8859-1" else None
        if not encoding:
            m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:4096], re.I)
            encoding = m.group(1).decode("ascii", "ignore") if m else "utf-8"
        try:
            return raw.decode(encoding, errors="replace")
        except LookupError:
            return raw.decode("utf-8", errors="replace")

    # ------------------------------------------------------------------ robots.txt
    def allowed_by_robots(self, url: str, provider: str = "website") -> bool:
        """True/False per robots.txt. Raises ProviderUnavailable when robots.txt cannot be fetched at all."""
        if not self.respect_robots:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            resp = self.get(origin + "/robots.txt", provider=provider, bucket=parts.hostname, page=True)
            parser: robotparser.RobotFileParser | None = robotparser.RobotFileParser()
            if resp.status >= 500:
                parser = None                          # RFC 9309: server error -> assume disallowed
            elif resp.status >= 400:
                parser.parse([])                       # no robots.txt -> everything allowed
            else:
                parser.parse(resp.text.splitlines())
            self._robots[origin] = parser
        parser = self._robots[origin]
        if parser is None:
            return False
        agent = self.user_agent.split("/")[0]
        return parser.can_fetch(agent, url)
