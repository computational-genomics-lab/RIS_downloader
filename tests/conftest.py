"""Shared test helpers. No test touches the network: every HTTP request goes through FakeTransport,
and any URL without a route raises ConnectionError (as if the machine were offline)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import requests
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict

from ris_downloader.http import HttpClient, ResponseCache

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str):
    return json.loads(fixture_text(name))


class FakeTransport(BaseAdapter):
    """requests adapter serving canned responses. Routes: list of (regex, response or list of responses).

    A response is (status, body, headers); body may be dict/list (sent as JSON) or str. A list of
    responses is consumed in order (to simulate e.g. 503 then 200); the last one repeats.
    """

    def __init__(self, routes=None):
        super().__init__()
        self.routes: list[tuple[re.Pattern, list]] = []
        self.calls: list[str] = []
        for pattern, resp in (routes or []):
            self.add(pattern, resp)

    def add(self, pattern: str, resp) -> None:
        self.routes.append((re.compile(pattern), list(resp) if isinstance(resp, list) else [resp]))

    def send(self, request, **kwargs):
        self.calls.append(request.url)
        for rx, queue in self.routes:
            if rx.search(request.url):
                item = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(item, Exception):
                    raise item
                status, body, headers = (item + ({},))[:3] if isinstance(item, tuple) else (200, item, {})
                return self._response(request, status, body, headers)
        raise requests.ConnectionError(f"no route for {request.url} (tests never use the network)")

    @staticmethod
    def _response(request, status, body, headers):
        resp = requests.Response()
        resp.status_code = status
        resp.url = request.url
        resp.request = request
        if isinstance(body, (dict, list)):
            content = json.dumps(body).encode("utf-8")
            ctype = "application/json; charset=utf-8"
        else:
            content = (body or "").encode("utf-8")
            ctype = "text/html; charset=utf-8" if "<html" in (body or "").lower() else "text/plain; charset=utf-8"
        hdrs = CaseInsensitiveDict({"Content-Type": ctype})
        hdrs.update(headers or {})
        resp.headers = hdrs
        resp.encoding = "utf-8"
        resp._content = content
        resp._content_consumed = True
        resp.raw = None
        return resp

    def close(self):
        pass


@pytest.fixture
def transport():
    return FakeTransport()


@pytest.fixture
def make_client(tmp_path, transport):
    """Factory: HttpClient wired to the fake transport, a temp cache and a no-op sleep."""
    sleeps: list[float] = []

    def factory(*, cache=True, offline=False, refresh=False, **settings):
        session = requests.Session()
        session.mount("https://", transport)
        session.mount("http://", transport)
        base = {"max_retries": 2, "backoff_base_seconds": 0.01, "circuit_breaker_failures": 3,
                "min_interval_seconds": {"default": 0.0}, "respect_robots_txt": True}
        base.update(settings)
        rc = ResponseCache(tmp_path / "cache", enabled=cache, refresh=refresh)
        client = HttpClient(base, rc, "test-agent/1.0", offline=offline, session=session,
                            sleep=lambda s: sleeps.append(s))
        client.sleeps = sleeps
        return client

    return factory


def ok(body, headers=None):
    return (200, body, headers or {})


def not_found(body=None):
    return (404, body if body is not None else "Resource not found.", {})
