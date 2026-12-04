import time

import pytest
import requests

from ris_downloader.http import ProviderUnavailable, ResponseCache, redact
from conftest import not_found, ok


def test_retries_on_server_error_then_succeeds(make_client, transport):
    transport.add(r"example\.org/a", [(503, "busy", {}), (502, "bad", {}), ok({"x": 1})])
    client = make_client()
    resp = client.get("https://example.org/a", provider="p")
    assert resp.status == 200 and resp.json() == {"x": 1}
    assert len(transport.calls) == 3 and len(client.sleeps) == 2


def test_retry_after_header_is_honoured(make_client, transport):
    transport.add(r"example\.org/b", [(429, "slow down", {"Retry-After": "7"}), ok({"ok": True})])
    client = make_client()
    assert client.get("https://example.org/b", provider="p").ok
    assert 7.0 in client.sleeps


def test_retry_after_beyond_limit_makes_provider_unavailable(make_client, transport):
    transport.add(r"example\.org/c", (429, "quota", {"Retry-After": "3600"}))
    client = make_client(backoff_max_seconds=60)
    with pytest.raises(ProviderUnavailable, match="retry after 3600"):
        client.get("https://example.org/c", provider="p")
    assert len(transport.calls) == 1


def test_not_found_is_a_response_not_an_error(make_client, transport):
    transport.add(r"example\.org/missing", not_found())
    assert make_client().get("https://example.org/missing", provider="p").status == 404


def test_connection_failures_trip_the_circuit_breaker(make_client, transport):
    client = make_client(circuit_breaker_failures=2)
    for _ in range(2):
        with pytest.raises(ProviderUnavailable):
            client.get("https://unreachable.invalid/x", provider="p")
    assert client.is_disabled("p")
    calls = len(transport.calls)
    with pytest.raises(ProviderUnavailable, match="skipped"):
        client.get("https://unreachable.invalid/y", provider="p")
    assert len(transport.calls) == calls               # no request once the breaker is open
    assert not client.is_disabled("other")             # other providers unaffected


def test_cache_serves_repeat_requests_without_network(make_client, transport):
    transport.add(r"example\.org/doc", ok({"v": 1}))
    client = make_client()
    client.get("https://example.org/doc", {"mailto": "me@example.org"}, provider="p")
    again = client.get("https://example.org/doc", {"mailto": "someone@else.org"}, provider="p")
    assert again.from_cache and len(transport.calls) == 1      # mailto is not part of the cache key
    assert client.stat("p").cache_hits == 1


def test_negative_cache_expires(tmp_path):
    cache = ResponseCache(tmp_path, negative_ttl_hours=0)
    from ris_downloader.http import Response
    cache.put("https://x.org/404", Response(404, "https://x.org/404"))
    time.sleep(0.01)
    assert cache.get("https://x.org/404") is None
    cache2 = ResponseCache(tmp_path / "b", negative_ttl_hours=24)
    cache2.put("https://x.org/404", Response(404, "https://x.org/404"))
    assert cache2.get("https://x.org/404").status == 404


def test_errors_are_not_cached(make_client, transport):
    transport.add(r"example\.org/err", [(500, "x", {}), (500, "x", {}), (500, "x", {}), ok({"fine": 1})])
    client = make_client(max_retries=2)
    with pytest.raises(ProviderUnavailable):
        client.get("https://example.org/err", provider="p")
    assert client.get("https://example.org/err", provider="q").json() == {"fine": 1}


def test_offline_mode_uses_cache_only(make_client, transport):
    transport.add(r"example\.org/o", ok({"v": 2}))
    make_client().get("https://example.org/o", provider="p")
    offline = make_client(offline=True)
    assert offline.get("https://example.org/o", provider="p").from_cache
    with pytest.raises(ProviderUnavailable, match="offline"):
        offline.get("https://example.org/not-cached", provider="p")


def test_force_refresh_bypasses_cache(make_client, transport):
    transport.add(r"example\.org/f", ok({"v": 3}))
    make_client().get("https://example.org/f", provider="p")
    make_client(refresh=True).get("https://example.org/f", provider="p")
    assert len(transport.calls) == 2


def test_robots_txt_is_respected(make_client, transport):
    transport.add(r"site\.org/robots\.txt", ok("User-agent: *\nDisallow: /private/\n"))
    client = make_client()
    assert client.allowed_by_robots("https://site.org/public/page")
    assert not client.allowed_by_robots("https://site.org/private/page")


def test_redaction_of_secrets():
    assert redact("https://api.openalex.org/works?api_key=SECRET&mailto=me@x.org&q=1") == \
        "https://api.openalex.org/works?api_key=***&mailto=***&q=1"


def test_pacing_between_requests_to_same_bucket(make_client, transport):
    transport.add(r"example\.org/p", ok({}))
    client = make_client(min_interval_seconds={"slow": 5.0, "default": 0.0})
    client.get("https://example.org/p1", provider="p", bucket="slow")
    client.get("https://example.org/p2", provider="p", bucket="slow")
    assert client.sleeps and client.sleeps[-1] > 4.0
