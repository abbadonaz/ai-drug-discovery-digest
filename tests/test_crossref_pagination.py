"""Synthetic Crossref REST fixtures; transport is mocked and networking blocked."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from digest_core.cache import JsonSourceCache
from digest_core.models import PaperRecord, PipelineSettings
from sources import chemrxiv
from sources.cache_policy import production_cache_policies
from sources.crossref_pagination import CrossrefObservation
from sources.dates import PublicationWindow
from sources.retrieval import LiteratureRetriever, PaperSource


NOW = datetime(2026, 4, 7, 12, tzinfo=timezone.utc)
EMPTY = '<rss version="2.0"><channel/></rss>'
FEED = ('<rss version="2.0"><channel><item><title>Molecular docking</title>'
        '<description>Virtual screening for drug discovery</description>'
        '<link>https://chemrxiv.org/paper</link><pubDate>Mon, 06 Apr 2026 12:00:00 GMT</pubDate>'
        '</item></channel></rss>')
DEFAULT_TOTAL = object()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Live network prohibited")
    for obj, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (socket, "create_connection"), (socket, "getaddrinfo")):
        monkeypatch.setattr(obj, name, blocked)


def item(index=0, **updates):
    return {"DOI": f"10.26434/fixture-{index}", "title": ["Docking benchmark for ligand design"],
            "URL": f"https://chemrxiv.org/paper/{index}",
            "published": {"date-parts": [[2026, 4, 6]]}, **updates}


def transport(monkeypatch, records=(), *, total=DEFAULT_TOTAL, pages=None):
    calls = []
    def get(url, *, params, timeout, headers):
        assert url == chemrxiv.CROSSREF_API_URL and timeout == 30
        assert params["filter"] == "from-pub-date:2026-03-31,until-pub-date:2026-04-07,prefix:10.26434"
        assert params["sort"] == "published" and params["order"] == "desc"
        offset, rows = params["offset"], params["rows"]
        calls.append((offset, rows))
        values = pages[offset] if pages is not None else records[offset:offset + rows]
        if isinstance(values, Exception):
            raise values
        count = len(records) if total is DEFAULT_TOTAL else total(offset) if callable(total) else total
        response = {"message": {"items": values, "total-results": count}}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: response)
    monkeypatch.setattr(chemrxiv, "_make_session", lambda: SimpleNamespace(get=get))
    return calls


def parse():
    return chemrxiv._parse_crossref_entries(7, reference_time=NOW)


def observation(result):
    return next(route for route in result.diagnostics()["acquisition"]["routes"]
                if route["route"] == "chemrxiv.crossref")


@pytest.mark.parametrize("count,requests", [(0, 1), (1, 1), (50, 1), (51, 2), (75, 2), (200, 4), (501, 4)])
def test_one_multiple_zero_and_cap_boundaries(monkeypatch, count, requests):
    calls = transport(monkeypatch, [item(i) for i in range(count)])
    result = parse()
    route = observation(result)
    assert len(result) == min(count, 200) and len(calls) == requests
    assert sum(rows for _, rows in calls) <= 200
    assert max(offset for offset, _ in calls) <= 150
    assert route["provider_total"] == count
    assert route["fetched_records"] == route["parsed_records"] == route["accepted_records"] == len(result)
    assert route["page_limit"] == 4 and route["record_limit"] == 200
    assert route["requests_attempted"] == route["pages_requested"] == requests
    assert route["coverage_status"] == ("incomplete" if count > 200 else "complete")
    assert result.outcome == ("empty" if not count else "success")
    paging = route["pagination"]
    assert paging["stop_reason"] == ("cap_reached" if count > 200 else "provider_exhausted")
    assert paging["truncated_by_cap"] is (count > 200)
    assert paging["incomplete_due_to_failure"] is False


@pytest.mark.parametrize("cap,expected", [(1, [(0, 1)]), (75, [(0, 50), (50, 25)]),
                                         (200, [(0, 50), (50, 50), (100, 50), (150, 50)])])
def test_rows_argument_bounds_whole_acquisition(monkeypatch, cap, expected):
    calls = transport(monkeypatch, [item(i) for i in range(501)])
    result = chemrxiv._fetch_crossref_items(7, rows=cap, reference_time=NOW)
    assert calls == expected and len(result) == cap


@pytest.mark.parametrize("cap", [0, -1, True, 201, "200", 1.5])
def test_invalid_cap_rejected_before_transport(monkeypatch, cap):
    session = Mock(side_effect=AssertionError("No request allowed"))
    monkeypatch.setattr(chemrxiv, "_make_session", session)
    with pytest.raises(ValueError, match="between 1 and 200"):
        chemrxiv._fetch_crossref_items(7, rows=cap, reference_time=NOW)
    session.assert_not_called()


@pytest.mark.parametrize("total", [None, True, -1, "malformed", "9" * 5000, {"bad": "total"}])
def test_missing_malformed_totals_do_not_invent_exhaustiveness(monkeypatch, total):
    calls = transport(monkeypatch, [item(i) for i in range(75)], total=total)
    result = parse()
    route = observation(result)
    assert len(result) == 75 and calls == [(0, 50), (50, 50)]
    assert route["provider_total"] is None and route["coverage_status"] == "unknown"
    assert route["pagination"]["stop_reason"] == "unknown_total_short_page"
    assert result.outcome == "success"


def test_unknown_total_at_cap_stays_unknown(monkeypatch):
    calls = transport(monkeypatch, [item(i) for i in range(250)], total=None)
    result = parse()
    route = observation(result)
    assert len(calls) == 4 and len(result) == 200
    assert route["coverage_status"] == "unknown" and route["potential_truncation"] is True
    assert route["pagination"]["truncated_by_cap"] is None


def test_decimal_total_and_tight_final_page(monkeypatch):
    calls = transport(monkeypatch, [item(i) for i in range(51)], total="51")
    assert len(parse()) == 51 and calls == [(0, 50), (50, 1)]


def test_duplicate_doi_is_case_insensitive_and_consumes_budget(monkeypatch):
    records = [item(i) for i in range(200)]
    records[50] = item(50, DOI="HTTPS://doi.org/10.26434/FIXTURE-0", title=["Molecular docking changed title"])
    calls = transport(monkeypatch, records)
    result = parse()
    route = observation(result)
    assert len(result) == 199 and len(calls) == 4 and route["fetched_records"] == 200
    assert result[0]["title"] == "Docking benchmark for ligand design"
    assert route["pagination"]["duplicate_items"] == 1 and route["pagination"]["unique_items"] == 199
    assert route["pagination"]["incomplete_due_to_failure"] is True
    assert result.outcome == "partial" and route["coverage_status"] == "incomplete"


def test_repeated_identifiers_with_changed_metadata_stop_early(monkeypatch):
    first = [item(i) for i in range(50)]
    second = [item(i, title=["Updated molecular docking title"]) for i in reversed(range(50))]
    calls = transport(monkeypatch, total=150, pages={0: first, 50: second})
    result = parse()
    route = observation(result)
    assert calls == [(0, 50), (50, 50)] and len(result) == 50
    assert route["pagination"]["stop_reason"] == "repeated_page"
    assert route["pagination"]["duplicate_items"] == 50


def test_explicit_versions_and_unidentified_items_not_merged(monkeypatch):
    records = [item(i) for i in range(49)] + [item(49, DOI="10.26434/versioned", version=1),
        item(50, DOI="10.26434/versioned", version=2), item(51, DOI=None), item(52, DOI="malformed")]
    transport(monkeypatch, records)
    result = parse()
    assert len(result) == 53 and result.outcome == "success"
    assert [p["version"] for p in result if "version" in p] == ["1", "2"]


def test_explicit_provider_identifier_is_used_when_doi_missing(monkeypatch):
    records = [item(i) for i in range(60)]
    records[0] = item(0, DOI=None, preprint_id="explicit-provider-id")
    records[50] = item(50, DOI=None, preprint_id="explicit-provider-id")
    transport(monkeypatch, records)
    result = parse()
    assert len(result) == 59 and result[0]["preprint_id"] == "explicit-provider-id"
    assert observation(result)["pagination"]["duplicate_items"] == 1


@pytest.mark.parametrize("kind,expected,accepted,fetched", [
    ("empty", "empty_page", 50, 50), ("repeated", "repeated_page", 50, 100),
    ("short", "short_page", 51, 51), ("failure", "request_failed", 50, 50),
    ("malformed", "request_failed", 50, 50), ("parse", "parse_failed", 50, 100),
    ("total_changed", "total_changed", 100, 100),
])
def test_abnormal_later_page_preserves_earlier_records(monkeypatch, kind, expected, accepted, fetched):
    first = [item(i) for i in range(50)]
    second = {"empty": [], "repeated": first, "short": [item(50)],
              "failure": requests.HTTPError("PRIVATE", response=SimpleNamespace(status_code=503)),
              "malformed": "not an item list", "parse": [item(50, title=[123])] + [item(i) for i in range(51, 100)],
              "total_changed": [item(i) for i in range(50, 100)]}[kind]
    total = (lambda offset: 150 if offset == 0 else 151) if kind == "total_changed" else 150
    calls = transport(monkeypatch, total=total, pages={0: first, 50: second, 100: []})
    result = parse()
    route = observation(result)
    assert len(result) == accepted and calls[:2] == [(0, 50), (50, 50)]
    assert route["fetched_records"] == fetched
    assert result.outcome == "partial" and not result.completed
    assert route["pagination"]["stop_reason"] == expected
    assert route["pagination"]["incomplete_due_to_failure"] is True
    assert route["coverage_status"] == "incomplete"
    assert "PRIVATE" not in json.dumps(result.diagnostics())
    if kind == "failure":
        assert result.errors == [{"stage": "chemrxiv.crossref", "error_type": "HTTPError", "http_status": 503}]


@pytest.mark.parametrize("count", [51, 300])
def test_oversized_provider_page_is_counted_but_processing_stays_bounded(monkeypatch, count):
    calls = transport(monkeypatch, total=501, pages={0: [item(i) for i in range(count)]})
    result = parse()
    route = observation(result)
    assert calls == [(0, 50)] and len(result) == 50 and result.outcome == "partial"
    assert route["fetched_records"] == count and route["pagination"]["discarded_items"] == count - 50
    assert route["pagination"]["stop_reason"] == "oversized_page"
    assert route["pagination"]["cap_reached"] is False


def test_invalid_item_shapes_are_explicitly_discarded(monkeypatch):
    transport(monkeypatch, total=100, pages={0: [item(i) for i in range(50)], 50: [None] * 50})
    result = parse()
    route = observation(result)
    assert len(result) == 50 and result.outcome == "partial"
    assert route["fetched_records"] == 100 and route["pagination"]["discarded_items"] == 50
    assert route["pagination"]["stop_reason"] == "parse_failed"


def test_normalized_candidates_discarded_with_bad_page_are_counted(monkeypatch):
    transport(monkeypatch, total=52, pages={0: [item(i) for i in range(50)],
              50: [item(50), item(51, title=[123])]})
    result = parse()
    route = observation(result)
    assert len(result) == 50 and result.outcome == "partial"
    assert route["parsed_records"] == 51
    assert route["pagination"]["normalized_discarded_items"] == 1
    assert route["pagination"]["unprocessed_items"] == 1


def test_total_below_returned_is_inconsistent_not_complete(monkeypatch):
    transport(monkeypatch, [item(i) for i in range(3)], total=2)
    result = parse()
    route = observation(result)
    assert len(result) == 3 and result.outcome == "partial"
    assert route["provider_total"] is None
    assert route["pagination"]["stop_reason"] == "total_changed"


def test_later_missing_total_remains_unknown(monkeypatch):
    transport(monkeypatch, [item(i) for i in range(60)], total=lambda offset: 60 if offset == 0 else None)
    result = parse()
    route = observation(result)
    assert len(result) == 60 and result.outcome == "success"
    assert route["provider_total"] is None and route["coverage_status"] == "unknown"


def test_metadata_topic_date_counts_and_normalized_fields(monkeypatch):
    records = [item(0, title=[]), item(1, URL=""), item(2, title=["No matching topic"]),
               item(3, published={}), item(4, published={"date-parts": [[2026, 4]]}),
               item(5, published={"date-parts": [[2026, 3, 31]]}),
               item(6, published={"date-parts": [[2026, 4, 8]]}),
               item(7, title=["<b>Molecular docking</b> benchmark"], version=2, preprint_id="explicit-7",
                    abstract="<p>Virtual screening of H<sub>2</sub>O.</p>"), item(8)]
    transport(monkeypatch, records)
    result = parse()
    route = observation(result)
    assert route["fetched_records"] == 9 and route["parsed_records"] == 6 and route["accepted_records"] == 2
    assert route["metadata_skips"] == {"missing_title": 1, "missing_url": 1}
    assert route["gate_skips"] == {"topic_mismatch": 1}
    assert route["date_rejections"] == {"missing": 1, "malformed": 1, "before_window": 1, "after_window": 1}
    assert result[0]["title"] == "Molecular docking benchmark"
    assert result[0]["abstract"] == "Virtual screening of H2O."
    assert result[0]["version"] == "2" and result[0]["preprint_id"] == "explicit-7"
    assert result[1]["abstract_missing"] and result[1]["abstract_source"] == "title_fallback"
    assert all(p["retrieval_route"] == "chemrxiv.crossref" for p in result)
    assert all(PaperRecord.model_validate(p).to_dict()["doi"] == p["doi"] for p in result)


@pytest.mark.parametrize("primary_failure,later_failure,expected", [(False, False, "success"),
    (True, False, "partial"), (False, True, "partial")])
def test_paginated_supplier_and_health_reach_coordinator(monkeypatch, tmp_path, primary_failure, later_failure, expected):
    feeds = Mock(side_effect=requests.HTTPError(response=SimpleNamespace(status_code=403))) if primary_failure else Mock(return_value=EMPTY)
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", feeds)
    calls = transport(monkeypatch, [item(i) for i in range(60)]) if not later_failure else transport(
        monkeypatch, total=60, pages={0: [item(i) for i in range(50)], 50: requests.Timeout("PRIVATE")})
    policy = production_cache_policies(PipelineSettings())["chemrxiv"]
    cache = JsonSourceCache(tmp_path)
    fetch = Mock(side_effect=lambda: chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW))
    r = LiteratureRetriever([PaperSource("ChemRxiv", fetch, cache_policy=policy)], cache=cache,
                            reference_time=NOW, retry_attempts=2)
    result = r.fetch_all()
    assert len(result) == (50 if later_failure else 60) and len(calls) == 2
    assert fetch.call_count == feeds.call_count == 1
    assert r.last_report["outcome"] == r.last_report["sources"][0]["outcome"] == expected
    source = r.last_report["sources"][0]
    assert source["acquisition"]["successful_route"] == "chemrxiv.crossref"
    assert (tmp_path / "chemrxiv.json").exists() is (expected == "success")


def test_crossref_first_failure_falls_back_to_cambridge(monkeypatch):
    feeds = Mock(side_effect=[EMPTY, FEED])
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", feeds)
    calls = transport(monkeypatch, pages={0: requests.Timeout("PRIVATE")})
    result = chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW)
    assert calls == [(0, 50)] and feeds.call_count == 2
    assert len(result) == 1 and result.outcome == "partial"
    assert result.successful_route == result[0]["retrieval_route"] == "chemrxiv.cambridge"


def test_no_eligible_pages_still_fall_back(monkeypatch):
    feeds = Mock(side_effect=[EMPTY, FEED])
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", feeds)
    calls = transport(monkeypatch, [item(i, published={"date-parts": [[2024, 1, 1]]}) for i in range(60)])
    result = chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW)
    assert len(calls) == 2 and result.successful_route == "chemrxiv.cambridge"
    assert result.outcome == "success" and result.date_rejections == {"before_window": 60}


def test_all_failed_routes_keep_failed_health(monkeypatch):
    feeds = Mock(side_effect=requests.Timeout("PRIVATE"))
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", feeds)
    calls = transport(monkeypatch, pages={0: requests.Timeout("PRIVATE")})
    result = chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW)
    assert not result and result.outcome == "failed" and not result.completed
    assert len(result.errors) == 3 and calls == [(0, 50)] and feeds.call_count == 2
    assert result.successful_route is None


def test_cap_limited_healthy_cache_and_partial_write_protection(monkeypatch, tmp_path):
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", lambda _: EMPTY)
    calls = transport(monkeypatch, [item(i) for i in range(501)])
    policy = production_cache_policies(PipelineSettings())["chemrxiv"]
    r = LiteratureRetriever([PaperSource("ChemRxiv",
        lambda: chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW), cache_policy=policy)],
        cache=JsonSourceCache(tmp_path), reference_time=NOW, retry_attempts=1)
    assert len(r.fetch_all()) == 200 and len(calls) == 4
    assert r.last_report["outcome"] == "success"
    source = r.last_report["sources"][0]
    assert source["acquisition"]["routes"][1]["pagination"]["truncated_by_cap"] is True
    snapshot = (tmp_path / "chemrxiv.json").read_bytes()
    cached = r.fetch_all()
    assert len(cached) == 200 and len(calls) == 4
    assert r.last_report["sources"][0]["outcome"] == "cached"
    assert all(p["retrieval_route"] == "chemrxiv.crossref" for p in cached)
    r.cache_ttl_hours = -1
    transport(monkeypatch, total=100, pages={0: [item(i) for i in range(50)], 50: requests.Timeout("PRIVATE")})
    assert len(r.fetch_all()) == 50 and r.last_report["outcome"] == "partial"
    assert (tmp_path / "chemrxiv.json").read_bytes() == snapshot


def test_cache_profile_migration_and_paging_configuration(monkeypatch, tmp_path):
    policy = production_cache_policies(PipelineSettings())["chemrxiv"]
    old = replace(policy, acquisition={k: v for k, v in policy.acquisition.items()
                                      if k not in {"crossref_acquisition", "crossref_page_size", "crossref_max_pages",
                                                   "crossref_sort", "crossref_order"}})
    window = PublicationWindow.recent(7, NOW)
    signature = policy.signature(window, 7, "ChemRxiv")
    assert signature != old.signature(window, 7, "ChemRxiv")
    cache = JsonSourceCache(tmp_path)
    cache.set("chemrxiv", [item()], compatibility_signature=old.signature(window, 7, "ChemRxiv"))
    assert cache.get_stale("chemrxiv", compatibility_signature=signature) is None
    monkeypatch.setattr("sources.crossref_pagination.CROSSREF_PAGE_SIZE", 25)
    assert signature != production_cache_policies(PipelineSettings())["chemrxiv"].signature(window, 7, "ChemRxiv")


def test_pagination_diagnostics_are_bounded_and_sanitized():
    route = CrossrefObservation("chemrxiv.crossref", pagination_stop_reason="PRIVATE",
        pagination_issues={"PRIVATE": 1, "parse_failed": 2**64, "short_page": 1}, duplicate_items=2**64)
    data = route.to_dict()["pagination"]
    assert data["stop_reason"] == "unknown" and data["issues"] == {"short_page": 1}
    assert data["duplicate_items"] is None and "PRIVATE" not in json.dumps(data)
