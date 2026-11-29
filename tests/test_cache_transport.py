"""Compatibility and retry tests use only temporary caches and mocked transports."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest
import requests

from digest_core.cache import JsonSourceCache, retry_call
from digest_core.models import PipelineSettings
from sources.cache_policy import RetrievalCachePolicy, production_cache_policies
from sources.dates import PublicationWindow
from sources.outcomes import SourceResult, error_diagnostic
from sources.retrieval import LiteratureRetriever, PaperSource


NOW = datetime(2026, 4, 7, 12, tzinfo=timezone.utc)
WINDOW = PublicationWindow.recent(7, NOW)
PAPER = {"title": "Molecular docking", "abstract": "Drug discovery.", "source": "fixture",
         "url": "https://example.org/paper", "published": "2026-04-06"}
POLICY = RetrievalCachePolicy("fixture-provider", "molecular query", 100,
                              {"pagination": "offset-v1", "batch_size": 50})
PRIVATE = "api_key=PRIVATE private@example.org https://user:password@example.org/"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("Network forbidden in cache/transport tests")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr("digest_core.cache.time.sleep", lambda _: None)


def signature(policy=POLICY, days=7, reference=NOW, name="fixture"):
    return policy.signature(PublicationWindow.recent(days, reference), days, name)


def source(fetch, policy=POLICY, sdk=False):
    return PaperSource("fixture", fetch, cache_policy=policy,
                       sdk_retry_error_types=frozenset({"HTTPError", "URLError"}) if sdk else frozenset())


def retriever(fetch, cache=None, policy=POLICY, **kwargs):
    return LiteratureRetriever([source(fetch, policy, kwargs.pop("sdk", False))], cache=cache,
        reference_time=kwargs.pop("reference_time", NOW), days_back=kwargs.pop("days_back", 7), **kwargs)


def expire(cache, value, sig=None):
    cache.set("fixture", value, compatibility_signature=sig or signature())
    path = cache.cache_dir / "fixture.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["created_at"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path.read_bytes()


@pytest.mark.parametrize("papers", [[], [PAPER]])
def test_compatible_fresh_hit_including_empty(tmp_path, papers):
    cache = JsonSourceCache(tmp_path)
    fetch = Mock(return_value=papers)
    r = retriever(fetch, cache)
    first = r.fetch_all()
    assert r.fetch_all() == first and fetch.call_count == 1
    report = r.last_report["sources"][0]
    assert report["outcome"] == "cached" and report["cache_usage"] == "fresh"
    payload = json.loads((tmp_path / "fixture.json").read_text(encoding="utf-8"))
    assert payload["compatibility_signature"] == signature()
    assert all("compatibility_signature" not in p for p in first)


@pytest.mark.parametrize("changed", [
    replace(POLICY, scientific_query="different query"), replace(POLICY, provider="different-provider"),
    replace(POLICY, record_cap=200), replace(POLICY, date_policy_version="new-date-policy"),
    replace(POLICY, window_policy_version="new-window-policy"),
    replace(POLICY, acquisition={"pagination": "offset-v2", "batch_size": 50}),
    replace(POLICY, acquisition={"pagination": "offset-v1", "batch_size": 25}),
])
def test_changed_coverage_policy_is_fresh_and_stale_miss(tmp_path, changed):
    cache = JsonSourceCache(tmp_path)
    cache.set("fixture", [PAPER], compatibility_signature=signature())
    assert cache.get("fixture", compatibility_signature=signature(changed)) is None
    assert cache.get_stale("fixture", compatibility_signature=signature(changed)) is None
    fetch = Mock(return_value=[])
    r = retriever(fetch, cache, policy=changed)
    assert r.fetch_all() == [] and fetch.call_count == 1
    assert r.last_report["sources"][0]["cache_usage"] == "none"


@pytest.mark.parametrize("days,reference", [(8, NOW), (7, NOW + timedelta(microseconds=1)),
                                          (7, NOW - timedelta(days=14))])
def test_changed_lookback_or_exact_window_cannot_reuse_empty_cache(tmp_path, days, reference):
    cache = JsonSourceCache(tmp_path)
    cache.set("fixture", [], compatibility_signature=signature())
    fetch = Mock(return_value=[])
    r = retriever(fetch, cache, days_back=days, reference_time=reference)
    assert r.fetch_all() == [] and fetch.call_count == 1
    assert r.last_report["sources"][0]["outcome"] == "empty"


def test_signature_is_canonical_and_equivalent_utc_windows_match():
    reordered = replace(POLICY, acquisition={"batch_size": 50, "pagination": "offset-v1"})
    assert signature() == signature(reordered)
    assert signature() == signature(reference="2026-04-07T14:00:00+02:00")
    assert signature() != signature(name="another source")
    assert signature() != POLICY.signature(WINDOW, 8, "fixture")


@pytest.mark.parametrize("value", [[], [PAPER]])
def test_legacy_entries_are_misses_and_never_used_as_stale(tmp_path, value):
    cache = JsonSourceCache(tmp_path)
    cache.set("fixture", value)  # The old unsigned write interface remains callable.
    previous = (tmp_path / "fixture.json").read_bytes()
    assert cache.get("fixture", compatibility_signature=signature()) is None
    assert cache.get_stale("fixture", compatibility_signature=signature()) is None
    fetch = Mock(side_effect=RuntimeError(PRIVATE))
    r = retriever(fetch, cache, retry_attempts=1)
    assert r.fetch_all() == [] and r.last_report["outcome"] == "failed"
    assert r.last_report["sources"][0]["cache_usage"] == "none"
    assert (tmp_path / "fixture.json").read_bytes() == previous


def test_missing_policy_disables_cache_reads_and_writes(tmp_path):
    cache = JsonSourceCache(tmp_path)
    cache.set("fixture", [PAPER], compatibility_signature=signature())
    previous = (tmp_path / "fixture.json").read_bytes()
    fetch = Mock(return_value=[])
    r = retriever(fetch, cache, policy=None)
    assert r.fetch_all() == r.fetch_all() == [] and fetch.call_count == 2
    assert (tmp_path / "fixture.json").read_bytes() == previous
    assert cache.get("fixture") is None  # No assumed compatibility at the low-level boundary either.


def test_expired_compatible_cache_refreshes_on_success(tmp_path):
    cache = JsonSourceCache(tmp_path)
    expire(cache, [PAPER])
    assert cache.get("fixture", ttl_hours=24, compatibility_signature=signature()) is None
    fetch = Mock(return_value=[])
    r = retriever(fetch, cache)
    assert r.fetch_all() == [] and fetch.call_count == 1
    assert cache.get("fixture", ttl_hours=24, compatibility_signature=signature()).value == []


def test_expired_compatible_stale_data_survives_failed_refresh(tmp_path):
    cache = JsonSourceCache(tmp_path)
    previous = expire(cache, [PAPER])
    fetch = Mock(side_effect=HTTPError("https://example.invalid", 403, PRIVATE, None, None))
    r = retriever(fetch, cache)
    assert len(r.fetch_all()) == 1 and fetch.call_count == 1
    report = r.last_report["sources"][0]
    assert report["outcome"] == "cached" and report["cache_usage"] == "stale" and not report["completed"]
    assert r.last_report["outcome"] == "partial" and report["errors"][0]["http_status"] == 403
    assert (tmp_path / "fixture.json").read_bytes() == previous


@pytest.mark.parametrize("value", [[], [{**PAPER, "published": "2020-01-01"}]])
def test_stale_empty_or_ineligible_records_never_establish_fresh_emptiness(tmp_path, value):
    cache = JsonSourceCache(tmp_path)
    expire(cache, value)
    r = retriever(Mock(side_effect=RuntimeError(PRIVATE)), cache, retry_attempts=1)
    assert r.fetch_all() == [] and r.last_report["outcome"] == "failed"
    assert not r.last_report["sources"][0]["completed"]


def test_incompatible_expired_cache_cannot_rescue_new_configuration(tmp_path):
    cache = JsonSourceCache(tmp_path)
    previous = expire(cache, [PAPER])
    r = retriever(Mock(side_effect=RuntimeError(PRIVATE)), cache,
                  policy=replace(POLICY, record_cap=200), retry_attempts=1)
    assert r.fetch_all() == [] and r.last_report["outcome"] == "failed"
    assert r.last_report["sources"][0]["cache_usage"] == "none"
    assert (tmp_path / "fixture.json").read_bytes() == previous


def test_partial_live_results_do_not_replace_signed_cache_or_retry(tmp_path):
    cache = JsonSourceCache(tmp_path)
    previous = expire(cache, [PAPER])
    fetch = Mock(return_value=SourceResult([PAPER], completed=False,
                 errors=[{"stage": "pubmed.fetch", "error_type": "IncompleteResponse"}]))
    r = retriever(fetch, cache)
    assert len(r.fetch_all()) == 1 and r.last_report["outcome"] == "partial" and fetch.call_count == 1
    assert (tmp_path / "fixture.json").read_bytes() == previous


def test_signature_storage_does_not_retain_sensitive_policy_text(tmp_path):
    policy = replace(POLICY, scientific_query=PRIVATE, acquisition={"endpoint": PRIVATE})
    cache = JsonSourceCache(tmp_path)
    r = retriever(Mock(return_value=[]), cache, policy=policy)
    r.fetch_all()
    content = (tmp_path / "fixture.json").read_text(encoding="utf-8")
    assert PRIVATE not in content and "PRIVATE" not in json.dumps(r.last_report)
    assert len(signature(policy)) == 64


@pytest.mark.parametrize("status", [429, 403, 500, 503])
@pytest.mark.parametrize("style", ["urllib", "requests"])
def test_http_errors_have_only_sanitized_status_and_type(style, status):
    error = (HTTPError(PRIVATE, status, PRIVATE, None, None) if style == "urllib" else
             requests.HTTPError(PRIVATE, response=SimpleNamespace(status_code=status)))
    assert error_diagnostic("pubmed.search", error) == {
        "stage": "pubmed.search", "error_type": "HTTPError", "http_status": status}


@pytest.mark.parametrize("status", [True, -1, 999, "429", PRIVATE])
def test_invalid_http_status_is_not_serialized(status):
    error = RuntimeError(PRIVATE)
    error.code = status
    error.response = SimpleNamespace(status_code=status)
    assert error_diagnostic("source.fetch", error) == {"stage": "source.fetch", "error_type": "RuntimeError"}


@pytest.mark.parametrize("status,expected", [(403, 1), (400, 1), (429, 2), (500, 2)])
def test_requests_transport_retries_are_bounded_and_permanent_errors_not_retried(status, expected):
    fetch = Mock(side_effect=requests.HTTPError(PRIVATE, response=SimpleNamespace(status_code=status)))
    r = retriever(fetch)
    assert r.fetch_all() == [] and r.last_report["outcome"] == "failed"
    assert fetch.call_count == expected and "PRIVATE" not in json.dumps(r.last_report)


@pytest.mark.parametrize("error", [HTTPError(PRIVATE, 429, PRIVATE, None, None),
    HTTPError(PRIVATE, 500, PRIVATE, None, None), HTTPError(PRIVATE, 403, PRIVATE, None, None), URLError(PRIVATE)])
def test_sdk_transport_errors_are_not_retried_by_outer_loop(error):
    diagnostic = error_diagnostic("pubmed.search", error)
    fetch = Mock(return_value=SourceResult(completed=False, errors=[diagnostic]))
    r = retriever(fetch, sdk=True)
    assert r.fetch_all() == [] and fetch.call_count == 1
    assert r.last_report["outcome"] == "failed"


def test_timeout_not_handled_by_sdk_can_use_bounded_outer_retry():
    fetch = Mock(side_effect=TimeoutError(PRIVATE))
    r = retriever(fetch, sdk=True)
    assert r.fetch_all() == [] and fetch.call_count == 2


@pytest.mark.parametrize("kind", [429, 500, "connection"])
def test_entrez_internal_retry_budget_is_not_multiplied_by_coordinator(monkeypatch, kind):
    from Bio import Entrez
    error = URLError(PRIVATE) if kind == "connection" else HTTPError(PRIVATE, kind, PRIVATE, None, None)
    http = Mock(side_effect=error)
    sleep = Mock()
    monkeypatch.setattr(Entrez, "urlopen", http)
    monkeypatch.setattr(Entrez, "max_tries", 3)
    monkeypatch.setattr(Entrez, "sleep_between_tries", 15)
    monkeypatch.setattr(Entrez._open, "previous", 0)
    monkeypatch.setattr(Entrez.time, "sleep", sleep)
    def exhausted_sdk():
        try:
            Entrez._open(Request("https://example.invalid", method="GET"))
        except Exception as exc:
            return SourceResult(completed=False, errors=[error_diagnostic("pubmed.search", exc)])
    fetch = Mock(side_effect=exhausted_sdk)
    r = retriever(fetch, sdk=True)
    assert r.fetch_all() == [] and fetch.call_count == 1 and http.call_count == 3
    assert [call.args[0] for call in sleep.call_args_list] == ([15, 15] if kind == "connection" else [])
    assert "PRIVATE" not in json.dumps(r.last_report)


def test_nontransport_incomplete_response_can_retry_and_recover():
    fetch = Mock(side_effect=[SourceResult(completed=False,
        errors=[{"stage": "pubmed.fetch", "error_type": "IncompleteResponse"}]), [PAPER]])
    r = retriever(fetch, sdk=True)
    assert len(r.fetch_all()) == 1 and fetch.call_count == 2
    assert r.last_report["outcome"] == "partial"


def test_retry_waits_and_attempts_are_bounded(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr("digest_core.cache.time.sleep", sleep)
    fetch = Mock(side_effect=RuntimeError(PRIVATE))
    with pytest.raises(RuntimeError):
        retry_call(fetch, attempts=3, base_delay_seconds=5)
    assert fetch.call_count == 3 and [call.args[0] for call in sleep.call_args_list] == [5, 5]
    sleep.reset_mock()
    with pytest.raises(RuntimeError):
        retry_call(fetch, should_retry=lambda _: False)
    sleep.assert_not_called()


@pytest.mark.parametrize("attempts", [0, -1, 4, 15, True, 1.5])
def test_invalid_retry_budget_fails_before_fetch(attempts):
    fetch = Mock()
    with pytest.raises(ValueError):
        retriever(fetch, retry_attempts=attempts)
    with pytest.raises(ValueError):
        retry_call(fetch, attempts=attempts)
    fetch.assert_not_called()


@pytest.mark.parametrize("delay", [-1, 6, float("inf"), float("nan"), True])
def test_invalid_wait_budget_fails_before_fetch(delay):
    fetch = Mock()
    with pytest.raises(ValueError):
        retry_call(fetch, base_delay_seconds=delay)
    fetch.assert_not_called()


def test_provider_profiles_follow_active_queries_caps_vocabulary_and_route_identity(monkeypatch):
    from sources import pubmed, chemrxiv
    from triage import taxonomy
    settings = PipelineSettings()
    policies = production_cache_policies(settings)
    baseline = {name: policy.signature(WINDOW, 7, name) for name, policy in policies.items()}
    monkeypatch.setattr(pubmed, "QUERY", "different query")
    assert production_cache_policies(settings)["pubmed"].signature(WINDOW, 7, "pubmed") != baseline["pubmed"]
    monkeypatch.setattr(taxonomy, "FETCH_KEYWORDS", [*taxonomy.FETCH_KEYWORDS, "new fixture term"])
    assert production_cache_policies(settings)["chemrxiv"].signature(WINDOW, 7, "chemrxiv") != baseline["chemrxiv"]
    assert policies["chemrxiv"].acquisition["routes"] == [chemrxiv.CHEMRXIV_RSS, chemrxiv.CROSSREF_API_URL, chemrxiv.CAMBRIDGE_COE_RSS]
    assert policies["pubmed"].record_cap == 100 and policies["arxiv"].record_cap == 75


def test_active_date_policy_version_and_provider_identity_invalidate_profiles(monkeypatch):
    from sources import cache_policy, chemrxiv
    baseline = production_cache_policies(PipelineSettings())
    monkeypatch.setattr(cache_policy, "DATE_POLICY_VERSION", "new-fixture-version")
    changed = production_cache_policies(PipelineSettings())
    assert all(signature(baseline[name], name=name) != signature(changed[name], name=name) for name in baseline)
    monkeypatch.setattr(chemrxiv, "CHEMRXIV_RSS", "https://example.invalid/new-feed")
    assert signature(changed["chemrxiv"], name="chemrxiv") != signature(production_cache_policies(PipelineSettings())["chemrxiv"], name="chemrxiv")


def test_future_cache_timestamp_cannot_establish_fresh_empty_result(tmp_path):
    cache = JsonSourceCache(tmp_path)
    cache.set("fixture", [], compatibility_signature=signature())
    path = tmp_path / "fixture.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["created_at"] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    path.write_text(json.dumps(data), encoding="utf-8")
    assert cache.get("fixture", compatibility_signature=signature()) is None
    assert cache.get_stale("fixture", compatibility_signature=signature()) is None


def test_production_wiring_declares_compatibility_and_sdk_retry_ownership(monkeypatch):
    import run_pipeline
    monkeypatch.setattr(run_pipeline, "get_embedding_model", lambda: None)
    monkeypatch.delenv("DIGEST_REQUIRE_EMBEDDINGS", raising=False)
    pipeline = run_pipeline.build_pipeline()
    sources = pipeline.retriever.sources
    assert all(s.cache_policy is not None for s in sources)
    assert sources[0].sdk_retry_error_types == {"HTTPError", "UnexpectedEmptyPageError", "ConnectionError", "ConnectTimeout"}
    assert sources[1].sdk_retry_error_types == {"HTTPError", "URLError"}
    assert sources[2].sdk_retry_error_types == frozenset()


def test_production_wiring_accepts_a_pinned_literature_window(monkeypatch):
    import run_pipeline
    monkeypatch.setattr(run_pipeline, "get_embedding_model", lambda: None)
    monkeypatch.delenv("DIGEST_REQUIRE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("LITERATURE_REFERENCE_TIME", "2026-11-22T23:59:59+01:00")
    assert run_pipeline.build_pipeline().retriever.reference_time == datetime(
        2026, 11, 22, 22, 59, 59, tzinfo=timezone.utc,
    )
    monkeypatch.setenv("LITERATURE_REFERENCE_TIME", "2026-11-22T23:59:59")
    with pytest.raises(ValueError, match="LITERATURE_REFERENCE_TIME"):
        run_pipeline.build_pipeline()
