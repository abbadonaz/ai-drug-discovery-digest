"""Bounded, deterministic PubMed acquisition. Every transport is mocked."""
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

from sources import pubmed
from sources.pubmed_acquisition import PubMedAcquisition
from sources.cache_policy import RetrievalCachePolicy
from sources.retrieval import LiteratureRetriever, PaperSource
from digest_core.cache import JsonSourceCache


REFERENCE = "2026-04-07T12:00:00Z"
PRIVATE = "api_key=PRIVATE secret@example.org https://user:password@example.org"


@pytest.fixture(autouse=True)
def offline_batches(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("Network disabled for PubMed pagination tests")
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(pubmed, "PUBMED_BATCH_SIZE", 2)


def article(pmid, title="Molecular docking", date="2026-04-06"):
    parts = "" if not date else "".join(f"<{key}>{value}</{key}>" for key, value in zip(("Year", "Month", "Day"), date.split("-")))
    return (f"<PubmedArticle><PMID>{pmid}</PMID><ArticleTitle>{title}</ArticleTitle>"
            f"<Abstract><AbstractText>Drug discovery.</AbstractText></Abstract><PubDate>{parts}</PubDate></PubmedArticle>")


def page(ids, total="4", **fields):
    return {"IdList": ids, "Count": total, **fields}


def transport(monkeypatch, pages, responses=None):
    def read(handle):
        result = pages[handle["retstart"]]
        if isinstance(result, Exception):
            raise result
        return result
    def fetch(**kwargs):
        result = (responses or {}).get(kwargs["id"], [article(pmid) for pmid in kwargs["id"].split(",")])
        if isinstance(result, Exception):
            raise result
        xml = result if isinstance(result, str) else "<PubmedArticleSet>" + "".join(result) + "</PubmedArticleSet>"
        return SimpleNamespace(read=lambda: xml)
    search = Mock(side_effect=lambda **kwargs: kwargs)
    efetch = Mock(side_effect=fetch)
    monkeypatch.setattr(pubmed.Entrez, "esearch", search)
    monkeypatch.setattr(pubmed.Entrez, "read", read)
    monkeypatch.setattr(pubmed.Entrez, "efetch", efetch)
    return search, efetch


def run(cap=4):
    return pubmed.fetch_pubmed_papers(7, cap, reference_time=REFERENCE)


def obs(result):
    return result.diagnostics()["acquisition"]["routes"][0]


def ids(result):
    return [paper["url"].split("/")[-2] for paper in result]


@pytest.mark.parametrize("total,cap,expected,detail", [(1, 4, ["1"], "complete"),
    (4, 4, ["1", "2", "3", "4"], "complete"), (10, 4, ["1", "2", "3", "4"], "truncated"),
    (10, 3, ["1", "2", "3"], "truncated")])
def test_single_multi_exact_and_truncated_caps(monkeypatch, total, cap, expected, detail):
    pages = {offset: page([str(i) for i in range(offset + 1, min(offset + 2, total, cap) + 1)], str(total))
             for offset in range(0, min(total, cap), 2)}
    search, fetch = transport(monkeypatch, pages)
    result = run(cap)
    assert ids(result) == expected and result.outcome == "success" and result.completed
    a = obs(result)
    assert a["provider_total"] == total and a["ids_discovered"] == a["unique_records_fetched"] == len(expected)
    assert a["parsed_records"] == a["accepted_records"] == len(expected)
    assert a["coverage_detail"] == detail and a["record_limit"] == cap
    assert search.call_count == fetch.call_count == (len(expected) + 1) // 2
    assert a["requests_attempted"] <= a["request_limit"]
    assert all(c.kwargs["retmax"] <= 2 for c in search.call_args_list)
    assert sum(c.kwargs["retmax"] for c in search.call_args_list) <= cap
    for call in search.call_args_list:
        assert call.kwargs["term"] == pubmed.QUERY and call.kwargs["sort"] == "pub date"
        assert (call.kwargs["datetype"], call.kwargs["mindate"], call.kwargs["maxdate"]) == ("pdat", "2026/03/31", "2026/04/07")
    assert json.loads(json.dumps(result)) == list(result)


def test_efetch_order_and_duplicate_records_do_not_change_search_order(monkeypatch):
    transport(monkeypatch, {0: page(["2", "1"]), 2: page(["4", "3"])},
              {"2,1": [article("1"), article("2"), article("2")], "4,3": [article("3"), article("4")]})
    result = run()
    assert ids(result) == ["2", "1", "4", "3"] and result.outcome == "success"
    assert obs(result)["duplicate_records"] == 1 and obs(result)["fetched_records"] == 5
    assert obs(result)["unique_records_fetched"] == 4 and obs(result)["coverage_detail"] == "complete"


@pytest.mark.parametrize("second,termination,expected", [([], "empty_page", ["1", "2"]),
    (["1", "2"], "repeated_page", ["1", "2"]), (["2", "3"], "missing_ids", ["1", "2", "3"])])
def test_empty_and_duplicate_pages_stop_without_loop_or_refetch(monkeypatch, second, termination, expected):
    search, fetch = transport(monkeypatch, {0: page(["1", "2"]), 2: page(second)})
    result = run()
    assert ids(result) == expected and result.outcome == "partial" and not result.completed
    assert obs(result)["termination_reason"] == termination and obs(result)["coverage_detail"] == "incomplete"
    assert search.call_count == 2 and fetch.call_count == (1 if len(expected) == 2 else 2)
    assert all("1" not in call.kwargs["id"].split(",") for call in fetch.call_args_list[1:])


def test_short_page_is_explicit_incomplete_not_false_exhaustion(monkeypatch):
    search, fetch = transport(monkeypatch, {0: page(["1"], "10")})
    result = run()
    assert ids(result) == ["1"] and result.outcome == "partial"
    assert obs(result)["termination_reason"] == "short_page" and search.call_count == fetch.call_count == 1


def test_zero_hits_and_zero_cap_are_bounded(monkeypatch):
    search, fetch = transport(monkeypatch, {0: page([], "0")})
    result = run()
    assert result.outcome == "empty" and obs(result)["empty_reason"] == "zero_search_hits"
    assert obs(result)["coverage_detail"] == "complete" and search.call_count == 1
    fetch.assert_not_called()
    transport(monkeypatch, {0: page([], "50")})
    result = run(0)
    assert result == [] and obs(result)["coverage_detail"] == "truncated"
    assert obs(result)["requests_attempted"] == 1


@pytest.mark.parametrize("total", [None, "bad", "-1", "9" * 5000])
def test_unavailable_totals_still_respect_cap_and_stay_unknown(monkeypatch, total):
    search, fetch = transport(monkeypatch, {0: page(["1", "2"], total), 2: page(["3", "4"], total)})
    result = run()
    assert ids(result) == ["1", "2", "3", "4"] and result.outcome == "success"
    assert obs(result)["provider_total"] is None and obs(result)["coverage_detail"] == "unknown"
    assert obs(result)["termination_reason"] == "total_unavailable" and search.call_count == fetch.call_count == 2


@pytest.mark.parametrize("second", [[], ["3"]])
def test_unknown_total_stops_on_short_or_empty_page_without_claiming_exhaustion(monkeypatch, second):
    search, fetch = transport(monkeypatch, {0: {"IdList": ["1", "2"]}, 2: {"IdList": second}})
    result = run(6)
    assert ids(result) == ["1", "2", *second] and result.outcome == "success"
    assert obs(result)["coverage_detail"] == "unknown" and search.call_count == 2


def test_unknown_total_repeated_page_is_explicitly_incomplete(monkeypatch):
    search, fetch = transport(monkeypatch, {0: {"IdList": ["1", "2"]}, 2: {"IdList": ["1", "2"]}})
    result = run()
    assert ids(result) == ["1", "2"] and result.outcome == "partial"
    assert obs(result)["termination_reason"] == "repeated_page" and search.call_count == 2 and fetch.call_count == 1


def test_missing_count_field_is_unknown(monkeypatch):
    transport(monkeypatch, {0: {"IdList": ["1"]}})
    result = run()
    assert result.outcome == "success" and obs(result)["coverage_detail"] == "unknown"


def test_metadata_and_date_rejections_do_not_trigger_cap_refills(monkeypatch):
    search, fetch = transport(monkeypatch, {0: page(["1", "2"]), 2: page(["3", "4"])},
        {"1,2": [article("1", title=""), article("2", date="2027-01-01")],
         "3,4": [article("3", date=""), article("4")]})
    result = run()
    a = obs(result)
    assert ids(result) == ["4"] and result.outcome == "success"
    assert a["fetched_records"] == a["ids_discovered"] == 4 and a["parsed_records"] == 3 and a["accepted_records"] == 1
    assert a["metadata_skips"] == {"missing_title": 1} and a["date_rejections"] == {"after_window": 1, "missing": 1}
    assert a["coverage_detail"] == "complete" and search.call_count == fetch.call_count == 2


@pytest.mark.parametrize("stage", ["search", "fetch"])
@pytest.mark.parametrize("error", [HTTPError("https://example.invalid", 429, PRIVATE, None, None),
    HTTPError("https://example.invalid", 503, PRIVATE, None, None), URLError(PRIVATE), TimeoutError(PRIVATE)])
def test_later_transport_failures_keep_prior_papers_and_safe_errors(monkeypatch, stage, error):
    pages = {0: page(["1", "2"]), 2: error if stage == "search" else page(["3", "4"])}
    search, fetch = transport(monkeypatch, pages, {"3,4": error} if stage == "fetch" else None)
    result = run()
    assert ids(result) == ["1", "2"] and result.outcome == "partial" and not result.completed
    assert result.errors[-1]["stage"] == f"pubmed.{stage}"
    if isinstance(error, HTTPError):
        assert result.errors[-1]["http_status"] == error.code
    encoded = json.dumps(result.diagnostics())
    assert "PRIVATE" not in encoded and "password" not in encoded and "secret@example.org" not in encoded
    assert obs(result)["coverage_detail"] == "incomplete" and obs(result)["requests_attempted"] <= 4


def test_partial_later_efetch_retains_current_and_previous_records(monkeypatch):
    transport(monkeypatch, {0: page(["1", "2"]), 2: page(["3", "4"])}, {"3,4": [article("3")]})
    result = run()
    assert ids(result) == ["1", "2", "3"] and result.outcome == "partial"
    assert result.errors == [{"stage": "pubmed.fetch", "error_type": "IncompleteResponse"}]
    assert obs(result)["ids_discovered"] == 4 and obs(result)["unique_records_fetched"] == 3


def test_later_malformed_xml_keeps_previous_records(monkeypatch):
    transport(monkeypatch, {0: page(["1", "2"]), 2: page(["3", "4"])}, {"3,4": "<broken"})
    result = run()
    assert ids(result) == ["1", "2"] and result.outcome == "partial"
    assert result.errors[-1] == {"stage": "pubmed.fetch", "error_type": "ParseError"}


def test_individual_parse_failure_keeps_other_records(monkeypatch):
    transport(monkeypatch, {0: page(["1", "2"])})
    original = pubmed._parse_article
    def parse(node):
        if node.findtext(".//PMID") == "1":
            raise ValueError(PRIVATE)
        return original(node)
    monkeypatch.setattr(pubmed, "_parse_article", parse)
    result = run()
    assert ids(result) == ["2"] and result.outcome == "partial" and obs(result)["parse_errors"] == 1
    assert obs(result)["coverage_detail"] == "incomplete"


def test_warnings_remain_sanitized_and_do_not_force_health_failure(monkeypatch):
    fields = {"WarningList": {"PhraseIgnored": [PRIVATE]}}
    transport(monkeypatch, {0: page(["1", "2"], **fields), 2: page(["3", "4"], **fields)})
    result = run()
    assert result.outcome == "success" and obs(result)["coverage_detail"] == "unknown"
    assert obs(result)["provider_messages"] == {"warning.phrase_ignored": 2}
    assert "PRIVATE" not in json.dumps(result.diagnostics())


def test_changing_or_missing_later_count_does_not_claim_complete(monkeypatch):
    transport(monkeypatch, {0: page(["1", "2"]), 2: page(["3", "4"], "5")})
    result = run()
    assert ids(result) == ["1", "2", "3", "4"] and result.outcome == "partial"
    assert result.errors == [{"stage": "pubmed.search", "error_type": "ProviderTotalChanged"}]
    transport(monkeypatch, {0: page(["1", "2"]), 2: page(["3", "4"], None)})
    result = run()
    assert result.outcome == "success" and obs(result)["coverage_detail"] == "unknown"


def test_provider_limit_and_oversized_pages_do_not_expand_cap(monkeypatch):
    monkeypatch.setattr(pubmed, "PUBMED_SEARCH_LIMIT", 4)
    search, fetch = transport(monkeypatch, {0: page(["1", "2"], "10"), 2: page(["3", "4"], "10")})
    result = run(10)
    assert len(result) == 4 and obs(result)["termination_reason"] == "provider_limit"
    assert obs(result)["effective_record_limit"] == 4 and obs(result)["record_limit"] == 10
    transport(monkeypatch, {0: page(["1", "2", "3"], "10")})
    result = run(1)
    assert ids(result) == ["1"] and result.outcome == "partial"
    assert result.errors == [{"stage": "pubmed.search", "error_type": "OversizedSearchPage"}]


def test_invalid_and_unrequested_ids_are_not_accepted_or_logged(monkeypatch):
    transport(monkeypatch, {0: page(["1", PRIVATE])})
    result = run()
    assert ids(result) == ["1"] and result.outcome == "partial" and obs(result)["invalid_ids"] == 1
    transport(monkeypatch, {0: page(["1", "2"])}, {"1,2": [article("1"), article("999")]})
    result = run()
    assert ids(result) == ["1"] and result.outcome == "partial" and obs(result)["unrequested_records"] == 1


def test_first_page_failure_and_partial_data_preserve_retriever_cache_policy(monkeypatch, tmp_path):
    transport(monkeypatch, {0: page(["1", "2"]), 2: RuntimeError(PRIVATE)})
    cache = JsonSourceCache(tmp_path)
    retriever = LiteratureRetriever([PaperSource("PubMed", lambda: run(), cache_policy=RetrievalCachePolicy("pubmed", pubmed.QUERY, 4))], cache=cache, reference_time=REFERENCE)
    assert len(retriever.fetch_all()) == 2 and retriever.last_report["outcome"] == "partial"
    assert not (tmp_path / "pubmed.json").exists()
    assert retriever.last_report["sources"][0]["acquisition"]["routes"][0]["ids_discovered"] == 2
    transport(monkeypatch, {0: RuntimeError(PRIVATE)})
    result = run()
    assert result == [] and result.outcome == "failed" and obs(result)["coverage_detail"] == "incomplete"


@pytest.mark.parametrize("cap", [-1, True, "5", 1.5, 2**64])
def test_invalid_cap_cannot_enable_unbounded_retrieval(cap):
    with pytest.raises(ValueError):
        run(cap)


def test_pagination_serializer_bounds_counters_and_never_echoes_unknown_values():
    a = PubMedAcquisition("pubmed", search_returned_records=PRIVATE,
                          request_limit=2**100, termination_reason=PRIVATE)
    encoded = json.dumps(a.to_dict())
    assert "PRIVATE" not in encoded and "password" not in encoded
    assert a.to_dict()["search_returned_records"] is None and a.to_dict()["request_limit"] is None
    assert a.to_dict()["termination_reason"] == "unknown" and len(encoded) < 3000
